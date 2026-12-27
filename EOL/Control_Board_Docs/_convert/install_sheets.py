"""Copy the operator's HTML sheets into the MES frontend for the Control Board.

2026-11-05.  Copies each sheet from Control_Board_Docs to
mes-frontend/public/control-board-docs/ under its clean name and appends a small
script: the Control Board asks the sheet (postMessage "cb-zoom") to zoom itself
to the frame width.  A CSS-transform scale of the whole frame made Firefox drop
1 px table lines (operator's laptop: Track Record Sheet columns 7-10 merged);
zoom re-lays the sheet out at the final size so every line keeps at least one
device pixel.  The sheet answers "cb-zoom-ok" only when the browser supports
CSS zoom; without an answer the Control Board falls back to the transform.
The Track Record Sheet also gets line / month dropdowns and its cycle time and
target from Standard Data (TRACK_SCRIPT, data posted in by the Control Board).

usage: python3 install_sheets.py <Control_Board_Docs dir> <public/control-board-docs dir>
"""
import base64, hashlib, os, re, sys

SHEETS = {
    "1_track-record-sheet.html": "track-record-sheet.html",
    "2_4M_Change_Control_Sheet_Editable.html": "4m-change-control-sheet.html",
    "3_Operator_status.html": "operator-status.html",
    "4_defect_record_sheet.html": "defect-recording-sheet.html",
    "4_defect_record_rec.html": "defect-recording-sheet-recliner.html",
    "5_safety_chart.html": "annual-safety-chart.html",
    # 2026-11-12 (operator): Sheet 12 and Sheet 10 formats
    "6_5s_daily_checksheet.html": "5s-daily-check-sheet.html",
    "7_q_chart.html": "q-chart.html",
    # 2026-11-14 (operator): Change Information Note, its own page in the main menu
    "8_change_info_note.html": "change-info-note.html",
    # 2026-11-19 (operator): Sheet 13 — SWCT monitoring check sheet + SWCT daily check sheet
    "11_swct_checksheet.html": "std-work-monitoring-check-sheet.html",
    "9_swct.html": "swct-daily-check-sheet.html",
    "9_swct_rec.html": "swct-daily-check-sheet-rec.html",      # 2026-12-12: Recliner SWCT (operator's file)
    "11_swct_checksheet_rec.html": "std-work-monitoring-check-sheet-rec.html",   # 2026-12-12: its 5 processes
    # 2026-12-11 (operator): Skill Matrix (Operator Skill Matrix / Flexibility Chart)
    "13_skill_matrix.html": "skill-matrix.html",
}
# These have no red TOYOTA BOSHOKU box: the 5S sheet has no logo place, the
# Q Chart's and the Change Information Note's "YOUR COMPANY" box becomes the
# logo through SHEET_FIXES.
NO_LOGO_BOX = {"5s-daily-check-sheet.html", "q-chart.html", "change-info-note.html",
               "std-work-monitoring-check-sheet.html", "swct-daily-check-sheet.html", "skill-matrix.html",
               "swct-daily-check-sheet-rec.html", "std-work-monitoring-check-sheet-rec.html"}

ZOOM_SCRIPT = """
<script>
/* MES Control Board: fit-to-width zoom requested by the page around this frame. */
(function () {
  var ok = window.CSS && CSS.supports && CSS.supports("zoom", "0.5");
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-zoom" || !ok) return;
    var z = Number(e.data.zoom) || 1;
    document.documentElement.style.zoom = (z === 1) ? "" : String(z);
    try { window.parent.postMessage({ type: "cb-zoom-ok", zoom: z }, "*"); } catch (x) {}
  });
})();
</script>
"""
MARK = "MES Control Board: fit-to-width zoom"

# 2026-11-06: the red "TOYOTA BOSHOKU" text box at the top-left of each sheet is
# the logo's place — it becomes the company logo (TB mark + name, as on the
# Hourly Report).  The box is built either in a JS string or as plain HTML, so
# the snippet uses double quotes only and no line breaks.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tb_logo.png"), "rb") as _f:
    LOGO_URI = "data:image/png;base64," + base64.b64encode(_f.read()).decode()
# 2026-11-06: "Print / Save PDF" opened the print dialog; the operator wants the
# PDF saved straight to the device, A3, as laid out -> Save PDF (cb-pdf.js,
# copied next to the sheets) + a separate Print button.
PRINT_BTN = '<button class="primary" onclick="window.print()">Print / Save PDF</button>'
PDF_BTNS = ('<button class="primary cb-pdf-btn" onclick="cbSavePdf()">Save PDF</button>'
            '<button onclick="window.print()">Print</button>')
# 2026-11-12 (operator: "q chart ka alignment dekh, 2-3 months me sahi nahi hai,
# aur Q structure ko bhi sahi kar de"): the format's outline + month placement
# script is replaced by q-chart-layout.js — every pyramid placed inside its
# segment clear of all lines (q_chart/qlayout.py search, q_chart/qgen.py writes
# the file from q_chart/layout.json), and the Q tail as one bar that replaces
# the NOVEMBER / DECEMBER divider instead of a white patch over the ring.
# (file, start marker, end marker incl., replacement file)
SHEET_BLOCKS = {
    "q-chart.html": [("        // 1. GENERATE SVG OVAL BACKGROUND",
                      "        document.getElementById('months-layer').innerHTML = monthsHTML;",
                      "q-chart-layout.js")],
}


def apply_blocks(dst, html, src):
    here = os.path.dirname(os.path.abspath(__file__))
    for start, end, fname in SHEET_BLOCKS.get(dst, []):
        if html.count(start) != 1 or html.count(end) != 1:
            raise SystemExit("%s: block markers not found once" % src)
        i, j = html.index(start), html.index(end) + len(end)
        with open(os.path.join(here, fname), encoding="utf-8") as f:
            html = html[:i] + f.read() + html[j:]
    return html


# 2026-11-12: the 5S and Q Chart formats style their print button inline
PRINT_BTN_ALT = '<button onclick="window.print()" style="background:#0056b3; color:#fff;">Print / Save PDF</button>'
PDF_BTNS_ALT = ('<button class="cb-pdf-btn" onclick="cbSavePdf()" style="background:#0056b3; color:#fff;">Save PDF</button>'
                '<button onclick="window.print()">Print</button>')
# 2026-12-11: the Skill Matrix's button says "(A3)"
PRINT_BTN_A3 = '<button onclick="window.print()" style="background:#0056b3; color:#fff;">Print / Save PDF (A3)</button>'
PDF_JS = ("cb-pdf.js", "cb-pdf-render.js")   # sheet side + drawing (shared with the Control Board)
# the script files are cached by browsers for an hour (serve_prod), the sheets
# are not: the tag carries a content version so a changed script loads at once
def pdf_scripts():
    """(cb-pdf.js text with the render version filled in, render text, cb-pdf.js version)"""
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "cb-pdf-render.js"), encoding="utf-8") as f:
        render = f.read()
    with open(os.path.join(here, "cb-pdf.js"), encoding="utf-8") as f:
        side = f.read().replace("__RENDER_V__", hashlib.md5(render.encode()).hexdigest()[:8])
    return side, render, hashlib.md5(side.encode()).hexdigest()[:8]
LOGO_BOX = re.compile(r'<div\s+style="border:\s*2px solid #(?:c00|d00|b30000);[^"]*">\s*TOYOTA(?:<br>|\s)BOSHOKU\s*</div>')
LOGO_HTML = ('<div style="text-align:center; line-height:1;">'
             '<img src="' + LOGO_URI + '" alt="Toyota Boshoku" style="display:block; margin:0 auto; height:44px; '
             'max-width:100%; object-fit:contain;">'
             '<div style="margin-top:3px; font-size:9px; font-weight:bold; color:#000; letter-spacing:0.3px; '
             'white-space:nowrap;">TOYOTA BOSHOKU</div></div>')

# Track Record Sheet only (2026-11-05): LINE NAME and MONTH become dropdowns and
# the Cycle Time / Target boxes of both shifts fill from Admin → Standard Data →
# Track Record.  2026-11-06: picking a line / month posts "cb-select" to the
# Control Board, which fetches /api/standard-data/track-record/sheet and posts
# it back (cb-data.sheet); every day's A–G, losses and the leader's signature
# fill both shifts, and manual edits keep G at one decimal.  The solid red target
# line, its value box and the black arrow move to the Target value on the graph
# scale.  2026-11-25 (operator): the dashed red line and its "90" box are removed; only the
# solid target line stays.  2026-11-25 (later): Loop Pipe lines carry two cycle times / two
# targets ("a / b sec." in the boxes, one solid line + value box per target).  The sheet is sandboxed (no login, no API), so the Control Board
# posts the data in ({type:"cb-data", lines, line_id, month}); opened on its own
# the sheet keeps its original text boxes.
# 2026-11-26 (operator): "drop-down ka sign bahut bada hai jiski wajah se line name cut off
# ho rha hai" - the browser's own dropdown arrow is drawn very big on the panels and took the
# room of the line name.  Every sheet dropdown draws this small arrow instead (screen only: the
# PDF shows plain text, print and the wall tiles hide it).  __SEL_ARROW__ in the scripts below.
_ARROW_SVG = ("<svg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'>"
              "<path d='M1 1l4 4 4-4' fill='none' stroke='#111' stroke-width='1.6' stroke-linecap='round' "
              "stroke-linejoin='round'/></svg>")
SEL_ARROW = ("-webkit-appearance:none;-moz-appearance:none;appearance:none;"
             "background-image:url(data:image/svg+xml;base64," + base64.b64encode(_ARROW_SVG.encode()).decode() + ");"
             "background-repeat:no-repeat;background-position:right 3px center;background-size:10px 6px")
SEL_FIT = """  // 2026-11-26: a name longer than its box (e.g. TWO_UA_GEAR_LIFT) is drawn a little smaller
  // (down to 65 %) so it is never cut off; the PDF copies the size.
  var selFitBox = document.createElement("span");
  selFitBox.style.cssText = "position:absolute;left:-9999px;top:0;visibility:hidden;white-space:pre";
  function selFit(s) {
    if (!s) return;
    if (!s.getAttribute("data-fs")) s.setAttribute("data-fs", getComputedStyle(s).fontSize);
    var base = parseFloat(s.getAttribute("data-fs")) || 14, o = s.options[s.selectedIndex];
    s.style.fontSize = base + "px";
    if (!o || !o.text || !s.parentNode) return;
    var cs = getComputedStyle(s);
    selFitBox.style.fontFamily = cs.fontFamily; selFitBox.style.fontWeight = cs.fontWeight; selFitBox.style.fontSize = base + "px";
    selFitBox.style.letterSpacing = cs.letterSpacing; selFitBox.textContent = o.text;
    s.parentNode.appendChild(selFitBox);
    var w = selFitBox.offsetWidth, room = s.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0) - 2;
    s.parentNode.removeChild(selFitBox);
    if (w > room && room > 20) s.style.fontSize = Math.max(Math.round(base * 0.65), Math.floor(base * room / w)) + "px";
  }"""
TRACK_SCRIPT = """
<script>
/* MES Control Board: line / month dropdowns + standard cycle time and target. */
(function () {
  var sheet = document.getElementById("mainSheet");
  if (!sheet) return;
  var MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  function cellAfter(label) {
    var tds = sheet.querySelectorAll("td");
    for (var i = 0; i < tds.length; i++) {
      if (tds[i].textContent.replace(/\\s+/g, " ").trim() === label && tds[i].nextElementSibling)
        return tds[i].nextElementSibling;
    }
    return null;
  }
  var ins = [].slice.call(sheet.querySelectorAll("input.cell-input"));
  var ctIn = ins.filter(function (i) { return /^16\\.36 sec\\.$/.test(i.value); });
  var tgIn = ins.filter(function (i) { return /^82 sec\\.$/.test(i.value); });
  var lineTd = cellAfter("LINE NAME:-"), monthTd = cellAfter("MONTH:-");
  var lineSel = null, monthSel = null, data = [];
  var remarks = ["", ""];                            // 2026-12-01: Standard Data remark per target (see placeTarget)
  var css = document.createElement("style");
  css.textContent = "select.cb-sel{width:100%;height:100%;min-height:24px;border:none;background:transparent;" +
    "font:inherit;font-size:13px;font-weight:bold;padding:2px 17px 2px 6px;cursor:pointer;outline:none;__SEL_ARROW__}" +
    "select.cb-sel:focus{background-color:#fff9c4}select.cb-sel::-ms-expand{display:none}" +
    "@media print{select.cb-sel{-webkit-appearance:none;appearance:none;background-image:none}}";
  document.head.appendChild(css);
  function fmt(v) { return (v === null || v === undefined || v === "") ? "" : (Number(v) + " sec."); }
  // 2026-11-25 (operator): Loop Pipe lines have two cycle times / two targets -> "a / b sec."
  function fmt2(a, b) {
    function e(v) { return v === null || v === undefined || v === ""; }
    if (e(b)) return fmt(a);
    return (e(a) ? "-" : Number(a)) + " / " + Number(b) + " sec.";
  }
  // the targets in a shift's Target box (one, or two for Loop Pipe; typed values count too)
  function targetsOf(idx) {
    var s = tgIn[idx] ? String(tgIn[idx].value || "") : "";
    return (s.match(/\\d+(?:\\.\\d+)?/g) || []).map(parseFloat).filter(function (t) { return t > 0; }).slice(0, 2);
  }
  function tell() {
    try { window.parent.postMessage({ type: "cb-select", line_id: lineSel ? lineSel.value : "",
                                      month: monthSel ? monthSel.value : "" }, "*"); } catch (x) {}
  }
  // status note in the toolbar (hidden when printing, like the toolbar)
  var bar = document.querySelector(".toolbar > div");
  var note = document.createElement("span");
  note.style.cssText = "margin-left:14px;font-size:12px;font-weight:600;color:#475569";
  if (bar) bar.appendChild(note);
  var CODES = ["A","B","C","D","E","F","G","M1","M2","M3","M4","M5","M6"];
  function cell(sh, code, day) { return document.getElementById(sh + "-" + code + "-" + day); }
  // 2026-11-12 (operator): the line leader's signature only on a day whose
  // column has values (MES or typed) - never on an empty day.  Leader = the
  // day's MES row, else the leader saved in Shift Allocation (`leads`).
  var lastSd = null;
  function colHas(sh, day) {
    return CODES.some(function (code) { var el = cell(sh, code, day); return !!(el && String(el.value).trim()); });
  }
  function signDay(sh, day) {
    var s1 = cell(sh, "S1", day);
    if (!s1) return;
    var td = s1.parentNode, old = td.querySelector("img.cb-sign");
    if (old) td.removeChild(old);
    s1.style.display = "";
    if (s1.getAttribute("data-cb-sign")) { s1.value = ""; s1.title = ""; s1.style.fontSize = ""; s1.removeAttribute("data-cb-sign");
                                            s1.readOnly = s1.hasAttribute("data-cb-lock"); }
    var sd = lastSd;
    if (!sd || s1.value || !colHas(sh, day)) return;
    var v = sd.shifts && sd.shifts[sh] ? sd.shifts[sh][String(day)] : null;
    var lid = (v && v.S1) || (sd.leads && sd.leads[sh] ? sd.leads[sh][String(day)] : null);
    var L = lid ? (sd.leaders || {})[lid] : null, name = (v && v.S1_name) || (L && L.name) || "";
    if (L && L.signature) {
      var img = document.createElement("img");
      img.className = "cb-sign"; img.src = L.signature; img.alt = L.name || ""; img.title = L.name || "";
      img.style.cssText = "display:block;max-width:100%;max-height:30px;margin:0 auto;object-fit:contain";
      s1.style.display = "none"; s1.setAttribute("data-cb-sign", "1"); td.insertBefore(img, s1);
    } else if (name) {
      s1.value = name; s1.title = name; s1.style.fontSize = "9px"; s1.setAttribute("data-cb-sign", "1");
      s1.removeAttribute("data-cb-lock"); s1.readOnly = true;          // auto signature: frozen
    }
  }
  sheet.addEventListener("input", function (e) {
    var m = /^([AB])-([A-Z0-9]+)-(\\d+)$/.exec((e.target && e.target.id) || "");
    if (m && m[2] !== "S1" && m[2] !== "S2") signDay(m[1], +m[3]);
  });
  function fillDays(sd) {
    var n = 0;
    lastSd = sd;
    ["A", "B"].forEach(function (sh) {
      var days = (sd && sd.shifts && sd.shifts[sh]) || {};
      for (var day = 1; day <= 31; day++) {
        var v = days[String(day)] || null;
        if (v) n++;
        CODES.forEach(function (code) {
          var el = cell(sh, code, day);
          if (!el) return;
          var has = !!(v && v[code] !== null && v[code] !== undefined && String(v[code]) !== "");
          el.value = has ? String(v[code]) : "";
          // 2026-11-13 (operator): what MES fills is frozen
          if (has) el.removeAttribute("data-cb-lock");
          el.readOnly = has || el.hasAttribute("data-cb-lock");
          el.classList.toggle("cb-mes", has);
        });
        trAdmDay(sh, day, v);
        var s1 = cell(sh, "S1", day);
        if (s1) { s1.value = ""; s1.title = ""; s1.style.fontSize = ""; s1.removeAttribute("data-cb-sign");
                  s1.readOnly = s1.hasAttribute("data-cb-lock"); }
        signDay(sh, day);
      }
      if (window.drawShiftGraph) drawShiftGraph(sh);
    });
    return n;
  }
  // manual edits recalculate C, F and G with G at one decimal (operator rule)
  window.updateShiftCalc = function (shift, day) {
    function num(code) { var el = cell(shift, code, day); return el ? parseFloat(el.value) : NaN; }
    var a = num("A"), b = num("B"), d = num("D"), e = num("E");
    var c = (!isNaN(a) || !isNaN(b)) ? (isNaN(a) ? 0 : a) + (isNaN(b) ? 0 : b) : num("C");
    var f = (!isNaN(d) || !isNaN(e)) ? (isNaN(d) ? 0 : d) + (isNaN(e) ? 0 : e) : num("F");
    if (!isNaN(a) || !isNaN(b)) cell(shift, "C", day).value = String(c);
    if (!isNaN(d) || !isNaN(e)) cell(shift, "F", day).value = String(f);
    if (!isNaN(c) && !isNaN(f) && f > 0) cell(shift, "G", day).value = (c / f * 60).toFixed(1);
    if (window.drawShiftGraph) drawShiftGraph(shift);
  };
  function fill() {
    var id = lineSel ? lineSel.value : "", row = null;
    for (var i = 0; i < data.length; i++) if (String(data[i].line_id) === id) row = data[i];
    // 2026-11-13: Standard Data values are frozen (typed only when Standard Data has none)
    function std(el, v, v2) {
      var has = [v, v2].some(function (x) { return x !== null && x !== undefined && x !== ""; });
      el.value = row ? fmt2(v, v2) : ""; el.placeholder = row ? "not set" : "";
      el.style.fontSize = el.value.length > 13 ? "16px" : "20px";     // "10.5 / 12.25 sec." fits the box
      if (has) el.removeAttribute("data-cb-lock");
      el.readOnly = has || el.hasAttribute("data-cb-lock");
    }
    ctIn.forEach(function (el) { std(el, row ? row.cycle_time : null, row ? row.cycle_time2 : null); });
    tgIn.forEach(function (el) { std(el, row ? row.target : null, row ? row.target2 : null); });
    remarks = [String((row && row.remark) || "").trim(), String((row && row.remark2) || "").trim()];
    placeTargets();
  }
  // Solid red target line, its value box and the black arrow follow the Target
  // box (2026-11-06; the operator drew them fixed at the 80 level labelled "82").
  // Same scale as the blue graph: the sheet's valToY() gives y inside the graph.
  // 2026-11-25 (operator): the dashed red line (drawn at the 90 level) and its "90" box are
  // removed: only the solid target line stays.
  var tcss = document.createElement("style");
  tcss.textContent = ".cb-tline{position:absolute;left:0;height:0;border-top:2.5px solid #ff0000;z-index:3;pointer-events:none}" +
    // 2026-12-01 (operator: "target ke side me remark ... track record sheet me target ki red line ke right side
    // end par chhote se box me"): the Standard Data remark of a target, beside its red line.  Later the same
    // evening (operator's drawing): "black vertical border ke baad, graph area ke andar nahi; light yellow,
    // border black, text black" - in the white margin right of the graph's border (about 30 px: the sheet
    // keeps its size, operator's choice), centred on the line; a longer remark wraps into more lines.
    ".cb-trem{position:absolute;z-index:4;pointer-events:none;box-sizing:border-box;width:max-content;max-width:25px;" +
    "padding:1px;border:1px solid #000;background:#fff9c4;color:#000;font-size:8.5px;font-weight:bold;letter-spacing:-.2px;" +
    "line-height:1.1;text-align:center;white-space:normal;overflow-wrap:anywhere;" +
    "-webkit-print-color-adjust:exact;print-color-adjust:exact}";
  document.head.appendChild(tcss);
  [].slice.call(sheet.querySelectorAll("td")).forEach(function (td) {
    var st = td.getAttribute("style") || "";
    if (st.indexOf("#ff0000") >= 0) td.setAttribute("style", st.replace(/border-bottom:[^;]*(solid|dashed) #ff0000[^;]*;?/, ""));
  });
  [].slice.call(sheet.querySelectorAll(".target-callout")).forEach(function (el) {
    var v = el.textContent.trim();
    if (v === "82" || v === "90") el.style.display = "none";
  });
  // Arrow (2026-11-06, operator): starts in the Target box just right of the
  // target value and points at the target line.  Graph px in the title cell:
  // title column 58+98+54 = 210 wide, Target value box = rows 17-19 (y 272-320).
  var COL_W = 210, TIP_X = 242, TAIL_Y = 296, ARROW_TIP_FIXED = 189;
  var meas = document.createElement("canvas").getContext("2d");
  function tailX(input) {
    var txt = input ? (input.value || input.placeholder || "") : "";
    var cs = input ? getComputedStyle(input) : null;
    meas.font = (cs ? cs.fontWeight : "400") + " " + ((input && input.style.fontSize) || "20px") + " " +
                (cs ? cs.fontFamily : "sans-serif");
    return Math.min(COL_W - 14, Math.max(COL_W / 2 + 10, COL_W / 2 + meas.measureText(txt).width / 2 + 8));
  }
  function drawArrow(svg, yTip, xTail) {
    if (!svg) return;
    var tailY = TAIL_Y * tallK;                     // the Target box's middle (taller rows: lower)
    var left = Math.min(xTail, TIP_X) - 10, top = Math.min(tailY, yTip) - 10;
    var sx = xTail - left, sy = tailY - top, px = TIP_X - left, py = yTip - top;
    var dx = px - sx, dy = py - sy, L = Math.sqrt(dx * dx + dy * dy) || 1, ux = dx / L, uy = dy / L;
    var bx = px - 12 * ux, by = py - 12 * uy, nx = -uy, ny = ux;
    function f(v) { return v.toFixed(1); }
    svg.setAttribute("width", String(Math.abs(TIP_X - xTail) + 20));
    svg.setAttribute("height", String(Math.abs(tailY - yTip) + 20));
    svg.style.right = "auto"; svg.style.bottom = "auto"; svg.style.left = left + "px"; svg.style.top = top + "px";
    svg.innerHTML = '<line x1="' + f(sx) + '" y1="' + f(sy) + '" x2="' + f(bx + 2 * ux) + '" y2="' + f(by + 2 * uy) +
      '" stroke="#000" stroke-width="2.5" /><polygon points="' + f(px) + "," + f(py) + " " + f(bx + 5.5 * nx) + "," +
      f(by + 5.5 * ny) + " " + f(bx - 5.5 * nx) + "," + f(by - 5.5 * ny) + '" fill="#000" />';
  }
  // 2026-11-26 (operator): "jin bhi lines par target kam hai un lines ke graph axis values adjust
  // kar de taki graph almost mid me rahe; Loop me 2 target hai toh double red line" - the operator's
  // scale (170 ... 50) stays for a target of 70-130 sec.; any other target gets an even scale with the
  // target(s) in the middle (Loop Pipe 25 / 24 sec. -> 34 ... 16, the two red lines 16 px apart).
  // Per shift, from that shift's Target box; a value beyond the scale stays on its edge, as before.
  var BASE_SCALE = [170, 150, 130, 110, 100, 90, 80, 70, 60, 50];
  var tallK = 1;                                     // graph row height / 16 px (see "cb-fill" below)
  var STEPS = [0.5, 1, 2, 3, 4, 5, 10, 15, 20, 25, 50, 100, 200, 500];
  var scaleOf = { A: BASE_SCALE, B: BASE_SCALE }, scaleShown = { A: BASE_SCALE.join(), B: BASE_SCALE.join() };
  function scaleFor(ts) {
    if (!ts.length) return BASE_SCALE;
    var m = ts.reduce(function (a, b) { return a + b; }, 0) / ts.length;
    if (m >= 70 && m <= 130) return BASE_SCALE;
    var s = STEPS[STEPS.length - 1];
    for (var i = 0; i < STEPS.length; i++) if (STEPS[i] >= m * 0.08) { s = STEPS[i]; break; }
    var top = Math.round((m + 4.5 * s) / s) * s;
    if (top - 9 * s < s) top = 10 * s;
    var out = [];
    for (var k = 0; k < 10; k++) out.push(Math.round((top - k * s) * 10) / 10);
    return out;
  }
  // y inside the graph (320 px, label k at 16 + 32 k) - the sheet's valToY() on this shift's scale
  function yOf(sh, v) { return yOf16(sh, v) * tallK; }
  function yOf16(sh, v) {
    var sc = scaleOf[sh] || BASE_SCALE, n = sc.length;
    if (v >= sc[0]) return 16;
    if (v <= sc[n - 1]) return 16 + (n - 1) * 32;
    for (var i = 0; i < n - 1; i++)
      if (v <= sc[i] && v >= sc[i + 1]) return 16 + i * 32 + (sc[i] - v) / (sc[i] - sc[i + 1]) * 32;
    return 160;
  }
  // the 10 scale label cells of a shift (rowspan 2, every second row from the graph's first row)
  function scaleCells(sh) {
    var cv = document.getElementById("canvas-" + sh), out = [];
    var tr = cv ? cv.parentNode.parentNode : null;
    for (var i = 0; i < 10 && tr; i++) {
      out.push([].slice.call(tr.children).filter(function (c) {
        return c.rowSpan === 2 && c.firstChild && c.firstChild.nodeType === 3 && /^\\s*\\d+(\\.\\d+)?\\s*$/.test(c.firstChild.nodeValue);
      })[0] || null);
      tr = tr.nextElementSibling ? tr.nextElementSibling.nextElementSibling : null;
    }
    return out;
  }
  var scaleTds = { A: scaleCells("A"), B: scaleCells("B") };
  function applyScale(sh, idx) {
    var sc = scaleFor(targetsOf(idx));
    scaleOf[sh] = sc;
    if (sc.join() === scaleShown[sh]) return;
    scaleShown[sh] = sc.join();
    scaleTds[sh].forEach(function (td, i) { if (td) td.firstChild.nodeValue = String(sc[i]); });
    if (window.drawShiftGraph) window.drawShiftGraph(sh);
  }
  // the sheet's graph, drawn on its shift's scale.  2026-11-27 (operator: "graph me colour daal de,
  // target and within target rahe toh green, target se upar rahe toh red"): a day at or under the
  // shift's Target is a green dot, above it a red one; the line is green below the target line and
  // red above it (split where it crosses).  Two targets (Loop Pipe): the higher one counts.
  // No target in the box: the old blue.
  var G_OK = "#16a34a", G_BAD = "#dc2626", G_NONE = "#0056b3";
  window.drawShiftGraph = function (shift) {
    var canvas = document.getElementById("canvas-" + shift);
    if (!canvas) return;
    var ctx = canvas.getContext("2d"), pts = [], i;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    var ts = targetsOf(shift === "B" ? 1 : 0), lim = ts.length ? Math.max.apply(null, ts) : null;
    var yT = lim === null ? null : yOf(shift, lim);
    for (var d = 1; d <= 31; d++) {
      var el = document.getElementById(shift + "-G-" + d), g = el ? parseFloat(el.value) : NaN;
      if (!isNaN(g) && g > 0) pts.push({ x: (d - 1) * 44 + 22, y: yOf(shift, g), v: g });
    }
    function path() { ctx.beginPath(); ctx.moveTo(pts[0].x, pts[0].y); for (i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y); }
    if (pts.length > 1) {
      ctx.lineWidth = 2;
      if (yT === null) { path(); ctx.strokeStyle = G_NONE; ctx.stroke(); }
      else {
        ctx.save(); ctx.beginPath(); ctx.rect(0, 0, canvas.width, yT); ctx.clip();
        path(); ctx.strokeStyle = G_BAD; ctx.stroke(); ctx.restore();
        ctx.save(); ctx.beginPath(); ctx.rect(0, yT, canvas.width, canvas.height - yT); ctx.clip();
        path(); ctx.strokeStyle = G_OK; ctx.stroke(); ctx.restore();
      }
    }
    for (i = 0; i < pts.length; i++) {
      ctx.beginPath(); ctx.arc(pts[i].x, pts[i].y, 4, 0, Math.PI * 2);
      ctx.fillStyle = lim === null ? G_NONE : (pts[i].v > lim ? G_BAD : G_OK); ctx.fill();
    }
    rsnLayout(shift, ctx);                           // 2026-12-09: the loss-reason notes (see below)
  };
  window.valToY = function (v) { return yOf("A", v); };
  function placeTarget(sh, idx) {
    var cv = document.getElementById("canvas-" + sh);
    if (!cv) return;
    applyScale(sh, idx);
    var host = cv.parentNode, scaleTd = host.previousElementSibling, titleTd = host.parentNode.firstElementChild;
    var svg = titleTd ? titleTd.querySelector("svg") : null;
    // 2026-11-25: one solid line + value box per target (Loop Pipe: two).  With two, the
    // upper line's box sits above its line and the lower one's below, so they never overlap.
    var ts = targetsOf(idx), ys = ts.map(function (t) { return yOf(sh, t); });
    [0, 1].forEach(function (k) {
      var line = host.querySelector(k ? ".cb-tline2" : ".cb-tline:not(.cb-tline2)");
      var call = scaleTd ? scaleTd.querySelector(k ? ".cb-tcall2" : ".cb-tcall") : null;
      if (!line) { line = document.createElement("div"); line.className = k ? "cb-tline cb-tline2" : "cb-tline"; host.appendChild(line); }
      if (!call && scaleTd) { call = document.createElement("div"); call.className = "target-callout " + (k ? "cb-tcall2" : "cb-tcall"); scaleTd.appendChild(call); }
      var ok = k < ts.length;
      line.style.display = ok ? "" : "none";
      if (call) call.style.display = ok ? "" : "none";
      if (!ok) return;
      var y = ys[k], above = ts.length > 1 && y < ys[1 - k];
      line.style.top = (y - 1.25) + "px"; line.style.width = cv.width + "px";
      if (call) { call.textContent = String(Math.round(ts[k] * 100) / 100); call.style.top = (above ? y - 16 : y + 2) + "px"; call.style.bottom = "auto"; }
    });
    // the remark boxes: just right of the graph's black border, each centred on its red line; two boxes
    // that would touch are moved apart evenly (the upper one up, the lower one down)
    var boxes = [], tabR = sheet.getBoundingClientRect().right, cvR = cv.getBoundingClientRect();
    var zk = cvR.width / cv.width || 1, wrapEl = document.querySelector(".sheet-wrapper");
    var past = Math.max(0, (tabR - cvR.right) / zk);                 // the black border beyond the canvas
    var room = wrapEl ? (wrapEl.getBoundingClientRect().right - tabR) / zk : 30;   // white margin up to the sheet edge
    [0, 1].forEach(function (k) {
      var rem = host.querySelector(k ? ".cb-trem2" : ".cb-trem:not(.cb-trem2)");
      var txt = k < ts.length ? remarks[k] : "";
      if (!txt) { if (rem) rem.style.display = "none"; return; }
      if (!rem) { rem = document.createElement("div"); rem.className = k ? "cb-trem cb-trem2" : "cb-trem"; host.appendChild(rem); }
      rem.textContent = txt; rem.title = txt; rem.style.display = "";
      rem.style.left = Math.round(cv.width + past + 1) + "px";
      rem.style.maxWidth = Math.max(16, Math.floor(room - 3)) + "px";
      boxes.push({ el: rem, h: rem.offsetHeight, top: ys[k] - rem.offsetHeight / 2 });
    });
    if (boxes.length === 2) {
      boxes.sort(function (a, b) { return a.top - b.top; });
      var over = boxes[0].top + boxes[0].h + 3 - boxes[1].top;
      if (over > 0) { boxes[0].top -= over / 2; boxes[1].top += over / 2; }
    }
    boxes.forEach(function (b) { b.el.style.top = Math.round(b.top) + "px"; });
    drawArrow(svg, ts.length ? ys[0] : ARROW_TIP_FIXED * tallK, tailX(tgIn[idx]));
    window.drawShiftGraph(sh);
  }
  function placeTargets() { placeTarget("A", 0); placeTarget("B", 1); }
  tgIn.forEach(function (el) { el.addEventListener("input", placeTargets); el.addEventListener("change", placeTargets); });
  placeTargets();

  // 2026-11-29 (operator): "Down is better" - fewer man seconds per piece is better, so a day on or
  // under the red target line is good.  Green down arrow + text in the free space of each shift's
  // title cell, under "Man Hour Per Piece / Sec."; on screen, in Save PDF and in print.
  var dcss = document.createElement("style");
  dcss.textContent =
    // block-level flex (not inline-flex): Save PDF's html2canvas painted an inline-flex box's
    // background over its arrow and text
    ".cb-down{position:absolute;left:0;right:0;bottom:16px;pointer-events:none;z-index:2}" +
    ".cb-down-in{display:flex;width:max-content;margin:0 auto;align-items:center;gap:8px;padding:5px 12px 5px 9px;" +
    "border:1.5px solid #16a34a;border-radius:8px;background:#f0fdf4;white-space:nowrap;" +
    "-webkit-print-color-adjust:exact;print-color-adjust:exact}" +
    ".cb-down svg{display:block;flex:none}" +
    ".cb-down-t{display:block;font-size:16px;font-weight:bold;line-height:1.1;color:#15803d}" +
    ".cb-down-s{display:block;font-size:10.5px;font-weight:bold;line-height:1.2;margin-top:2px;color:#334155}";
  document.head.appendChild(dcss);
  ["A", "B"].forEach(function (sh) {
    var cv = document.getElementById("canvas-" + sh);
    var titleTd = cv ? cv.parentNode.parentNode.firstElementChild : null;
    if (!titleTd || titleTd.querySelector(".cb-down")) return;
    var box = document.createElement("div");
    box.className = "cb-down";
    box.title = "Lower man seconds per piece is better: on or below the red target line is good.";
    box.innerHTML = '<div class="cb-down-in">' +
      '<svg width="22" height="30" viewBox="0 0 22 30" aria-hidden="true"><path d="M7 1h8v15h6L11 29 1 16h6z" fill="#16a34a"/></svg>' +
      '<div><span class="cb-down-t">Down is better</span><span class="cb-down-s">At or below target = Good</span></div></div>';
    titleTd.appendChild(box);
  });

  // 2026-11-06 (operator) — graph right edge: the day-31 cells carry both the
  // solid border (br-m) and the dotted one (br-h), and br-h wins (later rule),
  // so the graph had no black right edge.  Any such clash keeps the solid one.
  ["t", "b", "l", "r"].forEach(function (s) {
    [].slice.call(sheet.querySelectorAll("td.b" + s + "-m.b" + s + "-h")).forEach(function (td) { td.classList.remove("b" + s + "-h"); });
  });

  // Manager Sign 1/Week: one box per week (days 1-7, 8-14, 15-21, 22-28, 29-31)
  // instead of one per day.  The box keeps the week's first-day id.
  var WEEKS = [[1, 7], [8, 14], [15, 21], [22, 28], [29, 31]];
  ["A", "B"].forEach(function (sh) {
    WEEKS.forEach(function (w, n) {
      var keep = document.getElementById(sh + "-S2-" + w[0]);
      if (!keep) return;
      var td = keep.parentNode;
      for (var d = w[0] + 1; d <= w[1]; d++) {
        var x = document.getElementById(sh + "-S2-" + d);
        if (x && x.parentNode !== td) x.parentNode.parentNode.removeChild(x.parentNode);
      }
      td.colSpan = w[1] - w[0] + 1;
      if (w[1] === 31) { td.classList.remove("br-t"); td.classList.add("br-m"); }
      keep.placeholder = "Week " + (n + 1);
      keep.title = "Manager sign - week " + (n + 1) + " (days " + w[0] + "-" + w[1] + ")";
    });
  });
  // 2026-11-13: the day of each box (CELLS_SCRIPT locks all but today's)
  window.cbDateOf = function (el, P) {
    var m = /^([AB])-([A-Z0-9]+)-(\\d+)$/.exec(el.id || "");
    if (!m || !P.y || !P.m) return "";
    var dim = new Date(P.y, P.m, 0).getDate(), d = +m[3];
    if (m[2] === "S2") {
      for (var i = 0; i < WEEKS.length; i++) if (WEEKS[i][0] === d)
        return d > dim ? "X" : "W:" + cbYmd(P.y, P.m, d) + ":" + cbYmd(P.y, P.m, Math.min(WEEKS[i][1], dim));
      return "X";
    }
    return d <= dim ? cbYmd(P.y, P.m, d) : "X";
  };

  // Graph hover: point at a day to see its value (mouse; a tap on touch panels).
  // Ring on the point, dashed day line, and a box with the day's man hours per
  // piece against the target, man hours and parts.  Screen only (no-print).
  var hcss = document.createElement("style");
  hcss.textContent =
    ".cb-hov{position:absolute;left:0;top:0;z-index:6;cursor:crosshair}" +
    ".cb-vl{position:absolute;top:0;width:0;border-left:1px dashed #0056b3;opacity:.7;pointer-events:none;z-index:3;display:none}" +
    ".cb-dot{position:absolute;width:14px;height:14px;margin:-7px 0 0 -7px;border-radius:50%;box-sizing:border-box;" +
    "background:#fff;border:3px solid #0056b3;pointer-events:none;z-index:7;display:none}" +
    ".cb-tip{position:absolute;z-index:8;pointer-events:none;display:none;background:#0f172a;color:#fff;" +
    "font:12px/1.4 Arial,sans-serif;padding:6px 10px;border-radius:6px;white-space:nowrap;box-shadow:0 4px 14px rgba(0,0,0,.28)}" +
    ".cb-tip .h{font-weight:bold;font-size:13px}.cb-tip .ok{color:#86efac}.cb-tip .bad{color:#fca5a5}.cb-tip .m{color:#cbd5e1}" +
    "@media print{.no-print{display:none!important}}";
  document.head.appendChild(hcss);
  function val(sh, code, day) { var el = cell(sh, code, day), v = el ? parseFloat(el.value) : NaN; return isNaN(v) ? null : v; }
  var hovSize = [];
  ["A", "B"].forEach(function (sh, idx) {
    var cv = document.getElementById("canvas-" + sh);
    if (!cv) return;
    var host = cv.parentNode, W = cv.width, H = cv.height, hideT = null;   // H: graph height, kept current
    function mk(cls) { var e = document.createElement("div"); e.className = cls + " no-print"; host.appendChild(e); return e; }
    var vl = mk("cb-vl"), hov = mk("cb-hov"), dot = mk("cb-dot"), tip = mk("cb-tip");
    function size() { H = cv.height; vl.style.height = H + "px"; hov.style.width = W + "px"; hov.style.height = H + "px"; }
    size(); hovSize.push(size);
    function line(cls, text) { var d = document.createElement("div"); d.className = cls; d.textContent = text; tip.appendChild(d); }
    function hide() { vl.style.display = dot.style.display = tip.style.display = "none"; }
    function show(e) {
      clearTimeout(hideT);
      var r = hov.getBoundingClientRect();
      if (!r.width) return;
      var day = Math.min(31, Math.max(1, Math.floor((e.clientX - r.left) / r.width * W / 44) + 1));
      var x = (day - 1) * 44 + 22, g = val(sh, "G", day), y = H / 2;
      vl.style.left = x + "px"; vl.style.display = "block";
      tip.textContent = "";
      if (g === null || g <= 0) {
        dot.style.display = "none";
        line("h", "Day " + day); line("m", "No data");
      } else {
        y = yOf(sh, g);
        dot.style.left = x + "px"; dot.style.top = y + "px"; dot.style.display = "block";
        var ts = targetsOf(idx), c = val(sh, "C", day), f = val(sh, "F", day);
        line("h", "Day " + day + ": " + g + " sec.");
        ts.forEach(function (t, k) {
          line(g <= t ? "ok" : "bad", (g <= t ? "Within" : "Above") + " target" + (ts.length > 1 ? " " + (k + 1) : "") + " (" + t + " sec.)");
        });
        if (c !== null) line("m", "Man hour: " + c + " min");
        if (f !== null) line("m", "Parts: " + f);
        var rs = RSN && RSN[sh] ? RSN[sh][day] : "", lm = shiftLim(sh);
        if (rs) line("m", "Reason: " + (rs.length > 70 ? rs.slice(0, 67) + "\\u2026" : rs));
        else if (lm !== null && g > lm && !rsnWhy(day)) line("bad", "Tap the dot to write the loss reason");
      }
      tip.style.display = "block";
      var tw = tip.offsetWidth, th = tip.offsetHeight;
      var left = x + 14; if (left + tw > W) left = x - 14 - tw;
      var top = y - th - 12; if (top < 0) top = Math.min(H - th, y + 14);
      tip.style.left = left + "px"; tip.style.top = Math.max(0, top) + "px";
    }
    hov.addEventListener("pointermove", show);
    hov.addEventListener("pointerdown", show);
    hov.addEventListener("pointerleave", function (e) {
      clearTimeout(hideT);
      if (e.pointerType === "mouse") hide(); else hideT = setTimeout(hide, 2500);
    });
    // 2026-12-09: a red dot (above the target) or a day with a reason -> the loss-reason box
    hov.addEventListener("click", function (e) {
      var r = hov.getBoundingClientRect();
      if (!r.width) return;
      var day = Math.min(31, Math.max(1, Math.floor((e.clientX - r.left) / r.width * W / 44) + 1));
      var g = val(sh, "G", day), lm = shiftLim(sh);
      if ((g !== null && g > 0 && lm !== null && g > lm) || (RSN && RSN[sh] && RSN[sh][day])) { hide(); rsnOpen(sh, day); }
    });
  });
  // 2026-12-09 (operator: "track record sheet me jis date pe target se above aata hai toh us dot par jab mai
  // click karoon to ek comment box open ho jaye jisme mai loss reason likhoon ... wo comment us dot ke upar
  // visible rahe"; edit window "That day + next day", look "Note above the dot"): a tap on a red dot (a day
  // above its shift's target) opens a box for the loss reason, with that day's MES losses (rows M1-M6) as
  // one-tap reasons.  The reason is saved with the sheet (cell "#<A|B>-RSN-<day>" through the Control
  // Board's auto-save) and shown as a small yellow note above the dot - on screen, in Save PDF and in
  // print.  It can be written on the dot's production day and the next one (admin: any day up to today);
  // a saved copy is read-only.
  // Later the same day (operator: "comment box ko vertical kar de, only same day ki line me hi rehna
  // chahiye, left right dusre me naa ghuse"): the note is a narrow upright box INSIDE the dot's own day
  // column (at most 38 of its 44 px), the text running bottom to top as on the paper sheet; drawn on the
  // graph canvas itself, so Save PDF and print show it exactly as the screen.
  // 2026-12-18 (operator: "comment box par close time limit nahi chahiye, wo always open rahe, user kabhi bhi
  // comment add kar sakta hai poore month me"): the box of any day of the running month is open at any time
  // (was: its day and the next one); the day before today too, so the last day of a month can be written on
  // the 1st.  Earlier months stay closed (admin and a rejected week as before).
  var RSN = { A: {}, B: {} }, rsnCan = false, rsnToday = "", rsnAdmin = false, rsnScope = "", rsnPeriod = "",
      rsnReopen = [], rsnSeq = 900000, rsnPend = {}, rsnOv = null;
  var LOSS = [["M3", "M/C stop"], ["M2", "Change over"], ["M1", "M/C inspection"], ["M4", "Quality issue"],
              ["M5", "No parts"], ["M6", "Others"]];
  var RSN_MAX = 120;
  var rcss = document.createElement("style");
  rcss.textContent =
    ".cb-rsn-ov{position:fixed;top:0;left:0;right:0;bottom:0;z-index:50;background:rgba(15,23,42,.35);" +
    "display:flex;align-items:center;justify-content:center}" +
    ".cb-rsn{width:440px;max-width:92vw;box-sizing:border-box;background:#fff;border-radius:12px;" +
    "box-shadow:0 12px 40px rgba(0,0,0,.35);font:14px/1.4 Arial,sans-serif;color:#0f172a;padding:16px 18px;text-align:left}" +
    ".cb-rsn h3{margin:0 0 2px;font-size:17px}.cb-rsn .sub{font-weight:bold;font-size:13px;margin-bottom:8px;color:#b91c1c}" +
    ".cb-rsn .sub.ok{color:#15803d}.cb-rsn .lbl{font-size:12px;font-weight:bold;color:#475569;margin:8px 0 5px}" +
    ".cb-rsn .chips{display:flex;flex-wrap:wrap;gap:6px}" +
    ".cb-rsn .chip{border:1.5px solid #cbd5e1;background:#f8fafc;border-radius:16px;padding:5px 11px;" +
    "font:bold 13px Arial,sans-serif;cursor:pointer;color:#0f172a}.cb-rsn .chip:hover{border-color:#0056b3;background:#eff6ff}" +
    ".cb-rsn textarea{display:block;width:100%;box-sizing:border-box;min-height:72px;border:1.5px solid #94a3b8;" +
    "border-radius:8px;padding:8px;font:15px/1.35 Arial,sans-serif;resize:vertical}" +
    ".cb-rsn .ro{background:#fff9c4;border:1.5px solid #1e293b;border-radius:8px;padding:8px 10px;font-weight:bold}" +
    ".cb-rsn .why{font-size:12px;color:#64748b;margin-top:6px}.cb-rsn .err{font-size:13px;color:#b91c1c;font-weight:bold;margin-top:4px}" +
    ".cb-rsn .cnt{font-size:11px;color:#64748b;text-align:right;margin-top:2px}" +
    ".cb-rsn .btns{display:flex;justify-content:flex-end;gap:8px;margin-top:10px}" +
    ".cb-rsn button.b{border:none;border-radius:8px;padding:8px 18px;font:bold 14px Arial,sans-serif;cursor:pointer}" +
    ".cb-rsn button.save{background:#0056b3;color:#fff}.cb-rsn button.save:disabled{opacity:.45;cursor:default}" +
    ".cb-rsn button.cancel{background:#e2e8f0;color:#0f172a}" +
    "@media print{.cb-rsn-ov{display:none!important}}";
  document.head.appendChild(rcss);
  function pad2(n) { return (n < 10 ? "0" : "") + n; }
  function dayIso(day) { return rsnPeriod ? rsnPeriod + "-" + pad2(day) : ""; }
  function prevIso(iso) {
    var t = new Date(Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10)));
    t.setUTCDate(t.getUTCDate() - 1);
    return t.getUTCFullYear() + "-" + pad2(t.getUTCMonth() + 1) + "-" + pad2(t.getUTCDate());
  }
  function shiftLim(sh) { var ts = targetsOf(sh === "B" ? 1 : 0); return ts.length ? Math.max.apply(null, ts) : null; }
  function rsnWhy(day) {                           // "" = may be written, else why not
    if (!rsnCan) return rsnScope.indexOf("view|") === 0 ? "View only here: write the reason on the Control Board page"
                      : rsnScope ? "Saved copy: read-only" : "Pick a line in the Control Board filter to write a reason";
    var d = dayIso(day);
    if (!d || !/^\\d{4}-\\d{2}-\\d{2}$/.test(rsnToday) || rsnToday < "2000") return "Read-only";
    if (d > rsnToday) return "Future dates cannot be filled";
    if (rsnAdmin) return "";
    if (rsnReopen.some(function (r) { return r && r[0] <= d && d <= r[1]; })) return "";
    if (d.slice(0, 7) === rsnToday.slice(0, 7) || d === prevIso(rsnToday)) return "";
    return "This month is closed: a loss reason can be written during its own month only";
  }
  function rsnLayout(sh, ctx) {
    if (!RSN || !RSN[sh] || !ctx) return;          // called by drawShiftGraph before this part has run
    var H = ctx.canvas.height;
    for (var day = 1; day <= 31; day++) {
      var t = RSN[sh][day], g = val(sh, "G", day);
      if (!t || g === null || g <= 0) continue;
      rsnNote(ctx, t, (day - 1) * 44 + 22, yOf(sh, g), H);
    }
  }
  // one note: an upright box centred in the dot's day column (never wider than 38 px, so it never
  // reaches the next day), the text bottom to top in up to 2 lines; above the dot, or below it when
  // the text does not fit above; too long for either side = the roomier side, cut with "..."
  function rsnNote(ctx, text, x, y, H) {
    var GAP = 9, PAD = 5, MAXW = 38;
    var roomUp = y - GAP - 3, roomDn = H - 3 - (y + GAP);
    function font(fs) { ctx.font = "bold " + fs + "px Arial, sans-serif"; }
    function wrap(fs, room) {
      font(fs);
      var words = String(text).split(" "), lines = [], cur = "";
      for (var i = 0; i < words.length; i++) {
        var tryS = cur ? cur + " " + words[i] : words[i];
        if (!cur || ctx.measureText(tryS).width <= room - 2 * PAD) cur = tryS; else { lines.push(cur); cur = words[i]; }
      }
      if (cur) lines.push(cur);
      return lines;
    }
    function fits(fs, lines, room) {
      font(fs);
      return lines.length <= 2 && lines.every(function (l) { return ctx.measureText(l).width <= room - 2 * PAD; });
    }
    function fit(room) {
      if (room < 30) return null;
      for (var fs = 11; fs >= 9; fs--) { var L = wrap(fs, room); if (fits(fs, L, room)) return [fs, L]; }
      return null;
    }
    var up = true, f = fit(roomUp);
    if (!f) { var f2 = fit(roomDn); if (f2) { f = f2; up = false; } }
    if (!f) {                                       // too long: the roomier side, cut to fit
      up = roomUp >= roomDn;
      var room = Math.max(20, up ? roomUp : roomDn), L = wrap(9, room).slice(0, 2), last = L.length - 1;
      font(9);
      L.forEach(function (l, i) {
        var cut = l;
        while (cut.length > 1 && ctx.measureText(cut + (i === last ? "\\u2026" : "")).width > room - 2 * PAD) cut = cut.slice(0, -1);
        L[i] = cut + (i === last && (cut !== l || wrap(9, room).length > 2) ? "\\u2026" : "");
      });
      f = [9, L];
    }
    var fs = f[0], lines = f[1], len = 0;
    font(fs);
    lines.forEach(function (l) { len = Math.max(len, ctx.measureText(l).width); });
    var bh = Math.ceil(len + 2 * PAD), bw = Math.min(MAXW, Math.ceil(lines.length * (fs + 2) + 8));
    var top = Math.max(2, Math.min(H - 2 - bh, up ? y - GAP - bh : y + GAP)), left = x - bw / 2, r = 5;
    ctx.save();
    ctx.strokeStyle = "#1e293b";
    ctx.lineWidth = 1.5;                            // the line from the dot to the box, and a ring on the dot
    ctx.beginPath();
    if (up) { ctx.moveTo(x, y - 7); ctx.lineTo(x, top + bh); } else { ctx.moveTo(x, y + 7); ctx.lineTo(x, top); }
    ctx.stroke();
    ctx.beginPath(); ctx.arc(x, y, 6.5, 0, Math.PI * 2); ctx.lineWidth = 1.8; ctx.stroke();
    ctx.beginPath();                                // the box (rounded)
    ctx.moveTo(left + r, top); ctx.arcTo(left + bw, top, left + bw, top + bh, r); ctx.arcTo(left + bw, top + bh, left, top + bh, r);
    ctx.arcTo(left, top + bh, left, top, r); ctx.arcTo(left, top, left + bw, top, r); ctx.closePath();
    ctx.fillStyle = "#fff9c4"; ctx.fill(); ctx.lineWidth = 1.5; ctx.stroke();
    ctx.translate(x, top + bh / 2); ctx.rotate(-Math.PI / 2);   // bottom to top
    font(fs); ctx.fillStyle = "#111"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    lines.forEach(function (l, i) { ctx.fillText(l, 0, (i - (lines.length - 1) / 2) * (fs + 2)); });
    ctx.restore();
  }
  function rsnClose() { if (rsnOv && rsnOv.parentNode) rsnOv.parentNode.removeChild(rsnOv); rsnOv = null; }
  function rsnSave(sh, day, v, done) {
    var key = "#" + sh + "-RSN-" + day, ch = {}, dts = {}, s = ++rsnSeq;
    ch[key] = v; dts[key] = dayIso(day);
    rsnPend[s] = { sh: sh, day: day, v: v, done: done };
    try { window.parent.postMessage({ type: "cb-cells-save", seq: s, changes: ch, dates: dts, scope: rsnScope }, "*"); }
    catch (x) { delete rsnPend[s]; done(false, "no connection"); return; }
    setTimeout(function () { if (rsnPend[s]) { delete rsnPend[s]; done(false, "no answer, try again"); } }, 15000);
  }
  function rsnOpen(sh, day) {
    rsnClose();
    var g = val(sh, "G", day), lim = shiftLim(sh), cur = RSN[sh][day] || "", why = rsnWhy(day);
    var ov = document.createElement("div"); ov.className = "cb-rsn-ov no-print";
    var z = parseFloat(document.documentElement.style.zoom) || 1;
    if (z !== 1) ov.style.zoom = String(1 / z);      // the sheet zooms itself to fit: the box stays full size
    var box = document.createElement("div"); box.className = "cb-rsn"; ov.appendChild(box);
    function el(tag, cls, text, to) {
      var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text;
      (to || box).appendChild(e); return e;
    }
    el("h3", "", "Loss reason \\u00b7 Day " + day + " \\u00b7 " + sh + " shift");
    var above = g !== null && lim !== null && g > lim;
    el("div", "sub" + (above ? "" : " ok"), (g !== null ? g + " sec. per piece" : "No value") +
       (lim !== null ? (above ? " \\u00b7 above target " : " \\u00b7 within target ") + lim + " sec." : ""));
    if (why) {
      el("div", "ro", cur || "No reason written");
      el("div", "why", why);
      var b0 = el("div", "btns");
      var c0 = el("button", "b cancel", "Close", b0); c0.type = "button"; c0.onclick = rsnClose;
    } else {
      var ta = null;
      var losses = LOSS.map(function (l) { return [l[1], val(sh, l[0], day)]; })
                       .filter(function (l) { return l[1] !== null && l[1] > 0; })
                       .sort(function (a, b) { return b[1] - a[1]; });
      if (losses.length) {
        el("div", "lbl", "MES losses this day (tap to add)");
        var chips = el("div", "chips");
        losses.forEach(function (l) {
          var add = l[0] + " " + l[1] + " min";
          var b = el("button", "chip", add, chips); b.type = "button";
          b.onclick = function () {
            var v = ta.value.trim();
            if (v.indexOf(add) < 0) ta.value = (v ? v + ", " + add : add).slice(0, RSN_MAX);
            upd(); ta.focus();
          };
        });
      }
      el("div", "lbl", "Reason");
      ta = el("textarea"); ta.maxLength = RSN_MAX; ta.value = cur; ta.placeholder = "e.g. M/C breakdown 35 min";
      var cnt = el("div", "cnt"), err = el("div", "err"), bb = el("div", "btns");
      var cancel = el("button", "b cancel", "Cancel", bb); cancel.type = "button"; cancel.onclick = rsnClose;
      var save = el("button", "b save", "Save", bb); save.type = "button";
      var upd = function () {
        var v = ta.value.replace(/\\s+/g, " ").trim();
        cnt.textContent = ta.value.length + " / " + RSN_MAX;
        save.disabled = v === cur;
        save.textContent = !v && cur ? "Save (remove)" : "Save";
      };
      ta.addEventListener("input", upd); upd();
      save.onclick = function () {
        var v = ta.value.replace(/\\s+/g, " ").trim();
        save.disabled = true; err.textContent = ""; save.textContent = "Saving\\u2026";
        rsnSave(sh, day, v, function (ok, msg) {
          if (ok) rsnClose();
          else { err.textContent = "Not saved: " + (msg || "error"); save.disabled = false; save.textContent = "Save"; }
        });
      };
      setTimeout(function () { try { ta.focus(); } catch (x) { /* old browser */ } }, 60);
    }
    ov.addEventListener("click", function (e) { if (e.target === ov) rsnClose(); });
    document.body.appendChild(ov); rsnOv = ov;
    // the frame is as tall as the sheet and the page scrolls around it: open the box beside the tapped
    // dot (kept inside the frame), not mid-sheet - as the Operator sheet's symbol picker does
    try {
      var cvs = document.getElementById("canvas-" + sh), r = cvs.getBoundingClientRect();
      var dr = document.documentElement.getBoundingClientRect();
      var yy = r.top + (g !== null ? yOf(sh, g) : cvs.height / 2) / (cvs.height || 1) * r.height;
      var frac = dr.height > 0 ? (yy - dr.top) / dr.height : 0.5, Hh = ov.clientHeight, bh = box.offsetHeight;
      if (Hh > bh + 16 && frac >= 0 && frac <= 1) {
        ov.style.alignItems = "flex-start";
        box.style.marginTop = Math.round(Math.min(Hh - bh - 8, Math.max(8, frac * Hh - bh / 2))) + "px";
      }
    } catch (x) { /* centred */ }
  }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") rsnClose(); });
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (e.source !== window.parent || !d) return;
    if (d.type === "cb-cells") {
      rsnCan = !!d.canSave; rsnToday = String(d.today || ""); rsnAdmin = !!d.admin; rsnScope = String(d.scope || "");
      rsnPeriod = /^\\d{4}-\\d{2}$/.test(String(d.period || "")) ? String(d.period) : "";
      rsnReopen = Array.isArray(d.reopen) ? d.reopen : [];
      var c = d.cells || {}, next = { A: {}, B: {} };
      for (var k in c) {
        var m = /^#([AB])-RSN-(\\d{1,2})$/.exec(k), v = String(c[k] == null ? "" : c[k]).trim();
        if (m && v) next[m[1]][+m[2]] = v;
      }
      RSN = next;
      window.drawShiftGraph("A"); window.drawShiftGraph("B");
    } else if (d.type === "cb-cells-ack" && rsnPend[d.seq]) {
      var p = rsnPend[d.seq];
      delete rsnPend[d.seq];
      if (d.ok) { if (p.v) RSN[p.sh][p.day] = p.v; else delete RSN[p.sh][p.day]; window.drawShiftGraph(p.sh); }
      p.done(!!d.ok, d.error);
    }
  });

  // 2026-11-30 (operator, portrait panel 30.20: "sheet ki height thodi si badha de ... height width ratio
  // sahi nahi lag rha"): on a portrait panel the Control Board pop-up tells the sheet how tall it may be at
  // its fit-width zoom ({type:"cb-fill", h}; #cbfill=h in the frame address).  The graph, date, data and
  // comment rows of both shifts then grow by one factor (text keeps its size, nothing is stretched), up to
  // the shape of an A3 portrait page and never past the room given.  Printing uses the normal heights.
  // Only the panel pop-up sends it: the website, Control Board View and Historical are unchanged.
  var TALL_W = 1688, TALL_MAX = 1.414;              // sheet width at zoom 1; A3 portrait height / width
  var tallRoom = 0, tallRows = null, tallExtra = 0, tallCurK = 1, tallPrintK = 1, tallT = null;
  function tallList() {
    if (tallRows) return tallRows;
    tallRows = [];
    ["A", "B"].forEach(function (sh) {
      var cv = document.getElementById("canvas-" + sh), tr = cv ? cv.parentNode.parentNode : null;
      // 20 graph rows, the date row, 15 data rows, the comment row
      for (var i = 0; i < 37 && tr; i++, tr = tr.nextElementSibling) {
        if (i > 0 && tr.querySelector("canvas")) break;
        var h0 = parseFloat(tr.style.height) || 0;
        if (h0 > 0) tallRows.push({ tr: tr, h0: h0, graph: i < 20 });
      }
    });
    return tallRows;
  }
  function tallSet(k) {
    var ex = 0, gh = 16;
    tallList().forEach(function (r) {
      var h = Math.round(r.h0 * k * 4) / 4;          // quarter px: 20 graph rows = a whole-px canvas
      if (r.graph) gh = h;
      r.tr.style.height = h + "px";
      ex += h - r.h0;
    });
    tallExtra = ex; tallCurK = k;
    if (gh / 16 === tallK) return;
    tallK = gh / 16;
    ["A", "B"].forEach(function (sh) { var cv = document.getElementById("canvas-" + sh); if (cv) cv.height = Math.round(320 * tallK); });
    hovSize.forEach(function (f) { f(); });
    placeTargets();                                  // scale, target lines, arrows and graph at the new height
  }
  function tallApply() {
    tallT = null;
    if (window.matchMedia && window.matchMedia("print").matches) return;
    var z = parseFloat(document.documentElement.style.zoom) || 1;
    var base = document.body.getBoundingClientRect().bottom / z - tallExtra;   // as the page measures it (cb-size)
    var S = 0;
    tallList().forEach(function (r) { S += r.h0; });
    var want = tallRoom > 0 ? Math.min(tallRoom - 8, TALL_W * TALL_MAX) : base;
    var k = S > 0 ? Math.max(1, Math.min(1.6, 1 + (want - base) / S)) : 1;
    if (Math.abs(k - tallCurK) > 0.002) tallSet(k);
  }
  function tallSoon(ms) { clearTimeout(tallT); tallT = setTimeout(tallApply, ms); }
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data) return;
    if (e.data.type === "cb-fill") { tallRoom = Math.max(0, Number(e.data.h) || 0); tallSoon(0); }
    else if (e.data.type === "cb-format" && tallRoom > 0) tallSoon(200);      // the format line under the sheet
  });
  window.addEventListener("load", function () { if (tallRoom > 0) tallSoon(0); });
  window.addEventListener("beforeprint", function () { tallPrintK = tallCurK; if (tallCurK !== 1) tallSet(1); });
  window.addEventListener("afterprint", function () { if (tallPrintK !== 1) tallSet(tallPrintK); });
  var mFill = /[#&]cbfill=(\\d+)/.exec(location.hash || "");
  if (mFill) { tallRoom = Number(mFill[1]); tallApply(); }
__SEL_FIT__
  function buildLine(lines, pick) {
    if (!lineTd) return;
    if (!lineSel) {
      lineSel = document.createElement("select"); lineSel.className = "cb-sel";
      lineSel.addEventListener("change", function () { selFit(lineSel); fill(); tell(); });
      lineTd.innerHTML = ""; lineTd.appendChild(lineSel);
    }
    var keep = pick != null ? String(pick) : lineSel.value;
    var html = '<option value="">Select line</option>', zone = null;
    lines.forEach(function (l) {
      var z = l.zone_name || "No zone";
      if (z !== zone) { html += (zone === null ? "" : "</optgroup>") + '<optgroup label="' + z.replace(/"/g, "&quot;") + '">'; zone = z; }
      html += '<option value="' + l.line_id + '">' + String(l.line_name || "").replace(/</g, "&lt;") + "</option>";
    });
    lineSel.innerHTML = html + (zone === null ? "" : "</optgroup>");
    lineSel.value = keep;
    if (lineSel.value !== keep) lineSel.value = "";
  }
  function buildMonth(ym) {
    if (!monthTd) return;
    if (!monthSel) {
      monthSel = document.createElement("select"); monthSel.className = "cb-sel";
      monthSel.addEventListener("change", function () { selFit(monthSel); tell(); });
      monthTd.innerHTML = ""; monthTd.appendChild(monthSel);
      var now = new Date(), y = now.getFullYear(), html = "";
      for (var yy = y; yy >= y - 1; yy--) for (var m = 11; m >= 0; m--)
        html += '<option value="' + yy + "-" + (m < 9 ? "0" : "") + (m + 1) + '">' + MONTHS[m] + " " + yy + "</option>";
      monthSel.innerHTML = html;
      monthSel.value = y + "-" + (now.getMonth() < 9 ? "0" : "") + (now.getMonth() + 1);
    }
    if (ym && /^\\d{4}-\\d{2}$/.test(ym)) monthSel.value = ym;
  }
  // 2026-12-21 (operator: "admin ko every data edit aur delete karne ka right de de bhale hi wo automatic fill hota
  // ho ... delete password compulsory"; Track Record: delete = one day of a shift; "kahin bhi approval ke liye nahi
  // jana chahiye ... koi stamp bhi nahi"): on the Control Board page (the page sends trAdminEdit) the admin login may
  // change a box MES filled and delete a shift's day.  Saved on the server (/api/standard-data/track-record/admin-day,
  // the delete asks the delete password in the page); the sheet's own auto-save leaves those boxes alone (.cb-mesadm).
  var trAdmEdit = false, trSeq = 0, trPend = {}, trBtn = null, trBtnAt = null, trHideT = null;
  function trCan() { return trAdmEdit && rsnAdmin; }
  function trAdmDay(sh, day, v) {
    var on = trCan() && !!v && (!!v.adm || CODES.some(function (c) { return v[c] !== null && v[c] !== undefined && String(v[c]) !== ""; }));
    CODES.forEach(function (code) {
      var el = cell(sh, code, day);
      if (!el) return;
      el.classList.toggle("cb-mesadm", on);
      if (on) el.readOnly = el.hasAttribute("data-cb-lock");
      else if (el.classList.contains("cb-mes")) el.readOnly = true;
    });
  }
  function trAdmAll() {
    var sd = lastSd;
    ["A", "B"].forEach(function (sh) {
      var days = (sd && sd.shifts && sd.shifts[sh]) || {};
      for (var day = 1; day <= 31; day++) trAdmDay(sh, day, days[String(day)] || null);
    });
    if (!trCan()) trHide(true);
  }
  var trCss = document.createElement("style");
  trCss.textContent = ".cb-mesadm:not([readonly]){cursor:text}.cb-mesadm:not([readonly]):focus{background:#fff9c4!important}" +
    "td.cb-trtd{position:relative!important;overflow:visible!important}" +
    ".cb-trdel{position:absolute;z-index:60;left:50%;bottom:100%;transform:translateX(-50%);margin-bottom:2px;white-space:nowrap;" +
    "background:#c30010;color:#fff;border:none;border-radius:6px;font:bold 11px Arial,sans-serif;padding:4px 9px;cursor:pointer;" +
    "box-shadow:0 2px 8px rgba(0,0,0,.3)}@media print{.cb-trdel{display:none!important}}";
  document.head.appendChild(trCss);
  function trVals(sh, day) {
    var o = {};
    CODES.forEach(function (c) { var el = cell(sh, c, day); o[c] = el ? String(el.value == null ? "" : el.value).trim() : ""; });
    return o;
  }
  function trSet(sh, day, vals) {
    CODES.forEach(function (c) { var el = cell(sh, c, day); if (el) el.value = vals && vals[c] != null ? String(vals[c]) : ""; });
    signDay(sh, day);
    if (window.drawShiftGraph) drawShiftGraph(sh);
  }
  function trRow(sh, day) {
    if (!lastSd) lastSd = { shifts: { A: {}, B: {} } };
    if (!lastSd.shifts) lastSd.shifts = { A: {}, B: {} };
    if (!lastSd.shifts[sh]) lastSd.shifts[sh] = {};
    return lastSd.shifts[sh][String(day)] || (lastSd.shifts[sh][String(day)] = {});
  }
  function trPost(op, sh, day, vals) {
    var s = ++trSeq, iso = dayIso(day);
    if (!iso || !lineSel || !lineSel.value) return false;
    trPend[s] = { op: op, sh: sh, day: day, vals: vals };
    try {
      window.parent.postMessage({ type: "cb-tr-admin", seq: s, op: op, line_id: lineSel.value, date: iso, shift: sh,
                                  day: day, values: vals || null }, "*");
    } catch (x) { delete trPend[s]; return false; }
    setTimeout(function () {
      var p = trPend[s];
      if (!p) return;
      delete trPend[s];
      if (p.op === "save") trSet(p.sh, p.day, trRow(p.sh, p.day));
    }, 60000);                                       // the delete password prompt may take a while
    return true;
  }
  sheet.addEventListener("change", function (e) {
    var t = e.target, m = /^([AB])-([A-Z0-9]+)-(\\d+)$/.exec((t && t.id) || "");
    if (!m || !t.classList.contains("cb-mesadm") || !trCan() || CODES.indexOf(m[2]) < 0) return;
    trPost("save", m[1], +m[3], trVals(m[1], +m[3]));
  });
  function trHide(now) {
    clearTimeout(trHideT);
    var go = function () {
      if (trBtn && trBtn.parentNode) { trBtn.parentNode.classList.remove("cb-trtd"); trBtn.parentNode.removeChild(trBtn); }
      trBtnAt = null;
    };
    if (now) go(); else trHideT = setTimeout(go, 300);
  }
  function trShow(el, sh, day) {
    clearTimeout(trHideT);
    var key = sh + "-" + day, td = el.parentNode;
    if (trBtnAt === key && trBtn && trBtn.parentNode === td) return;
    trHide(true);
    if (!colHas(sh, day)) return;                    // nothing to delete
    if (!trBtn) {
      trBtn = document.createElement("button");
      trBtn.type = "button"; trBtn.className = "cb-trdel no-print"; trBtn.setAttribute("data-delete", "icon");
      trBtn.addEventListener("pointerdown", function (ev) { ev.preventDefault(); });   // keep the box focused
      trBtn.addEventListener("click", function (ev) {
        ev.preventDefault(); ev.stopPropagation();
        var a = trBtnAt ? trBtnAt.split("-") : null;
        if (!a) return;
        var sh2 = a[0], d2 = +a[1];
        trHide(true);
        if (!confirm("Delete day " + d2 + " of shift " + sh2 + " on this Track Record sheet?\\n" +
                     "All its values (A to G, M1 to M6) and its graph point go; MES does not fill it again."))
          return;
        trPost("delete", sh2, d2, null);
      });
    }
    trBtn.textContent = "Delete day " + day + " (" + sh + ")";
    td.classList.add("cb-trtd");
    td.appendChild(trBtn);
    trBtnAt = key;
  }
  sheet.addEventListener("focusin", function (e) {
    var t = e.target, m = /^([AB])-([A-Z0-9]+)-(\\d+)$/.exec((t && t.id) || "");
    if (m && trCan() && t.classList.contains("cb-mesadm") && CODES.indexOf(m[2]) >= 0) trShow(t, m[1], +m[3]);
  });
  sheet.addEventListener("focusout", function (e) { if (trBtnAt) trHide(false); });
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (e.source !== window.parent || !d) return;
    if (d.type === "cb-cells") { setTimeout(trAdmAll, 0); return; }   // rsnAdmin is set by the handler above
    if (d.type !== "cb-tr-admin-ack" || !trPend[d.seq]) return;
    var p = trPend[d.seq];
    delete trPend[d.seq];
    var row = trRow(p.sh, p.day);
    if (d.ok) {
      CODES.forEach(function (c) { row[c] = p.op === "delete" ? null : (p.vals[c] === "" ? null : p.vals[c]); });
      row.adm = 1;
      if (p.op === "delete") { trSet(p.sh, p.day, null); delete RSN[p.sh][p.day]; if (window.drawShiftGraph) drawShiftGraph(p.sh); }
      trAdmDay(p.sh, p.day, row);
    } else if (p.op === "save") {
      trSet(p.sh, p.day, row);                       // not saved: back to what the server has
    }
  });
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-data") return;
    trAdmEdit = !!e.data.trAdminEdit;
    data = Array.isArray(e.data.lines) ? e.data.lines : [];
    buildLine(data, e.data.line_id);
    buildMonth(e.data.month);
    selFit(lineSel); selFit(monthSel);
    fill();
    var sd = e.data.sheet, cur = lineSel ? lineSel.value : "", mon = monthSel ? monthSel.value : "";
    if (!cur) { fillDays(null); note.textContent = "Select a line to load MES data."; return; }
    if (e.data.loading) { note.textContent = "Loading MES data…"; return; }
    if (sd && String(sd.line_id) === cur && sd.month === mon) {
      var n = fillDays(sd);
      note.textContent = n ? ("MES data: " + n + " shift" + (n === 1 ? "" : "s") + " filled") : "No MES data for this month.";
    } else if (e.data.error) {
      fillDays(null); note.textContent = e.data.error;
    }
  });
  // Save PDF file name: "Track Record Sheet - <line> - <Mon YYYY>"
  window.cbPdfName = function () {
    var ln = lineSel && lineSel.value ? lineSel.options[lineSel.selectedIndex].text : "";
    var mo = monthSel ? monthSel.options[monthSel.selectedIndex].text : "";
    return ["Track Record Sheet", ln, mo].filter(Boolean).join(" - ");
  };
  // Clear keeps the line, month, cycle time and target (the original kept the two defaults).
  // MES values come back when the line or month is picked again.
  window.clearSheet = function () {
    if (!confirm("Clear all entered data? Line, month, cycle time and target stay.")) return;
    ins.forEach(function (el) { if (ctIn.indexOf(el) < 0 && tgIn.indexOf(el) < 0) el.value = ""; });
    if (window.drawShiftGraph) { drawShiftGraph("A"); drawShiftGraph("B"); }
  };
})();
</script>
"""
# 2026-11-06 (operator: "control board ke saare document me month aur line ke
# dropdown lagaa de agar unme hai"): the LINE and MONTH boxes of the 4M Change,
# Operator Status and Defect Recording sheets become dropdowns (4M: MONTH + YEAR).
# Same hand-off as the Track Record Sheet: the Control Board posts
# {type:"cb-data", lines, line_id, month, ...}; a pick inside the sheet posts
# "cb-select" back.  A sheet with MES data defines window.cbOnData(data, sel).
# __CFG__ = {"title": <file name>, "four": <4M layout>}.
SELECT_SCRIPT = """
<script>
/* MES Control Board: line / month dropdowns (lines posted in by the Control Board). */
(function () {
  var CFG = __CFG__;
  var MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  function norm(t) { return String(t || "").replace(/\\s+/g, " ").trim().toUpperCase(); }
  function field(re) {
    var tds = document.querySelectorAll("td");
    for (var i = 0; i < tds.length; i++) {
      if (!re.test(norm(tds[i].textContent))) continue;
      var nx = tds[i].nextElementSibling;
      return tds[i].querySelector("input") || (nx && nx.querySelector("input")) || null;
    }
    return null;
  }
  var f = {};
  if (CFG.four) {
    var hi = document.querySelectorAll("#tbody4M tr:nth-child(2) input.header-input");
    f = { line: hi[0], month: hi[1], year: hi[2] };
  } else {
    f = { line: field(/^LINE( NAME)? ?:-?$/), month: field(/^MONTH ?:-?$/) };
  }
  if (!f.line && !f.month) return;
  var css = document.createElement("style");
  css.textContent = "select.cb-sel{background:transparent;cursor:pointer;outline:none;padding:0 15px 0 6px;box-sizing:border-box;" +
    "max-width:100%;__SEL_ARROW__}select.cb-sel:focus{background-color:#fff9c4}select.cb-sel::-ms-expand{display:none}" +
    "@media print{select.cb-sel{background-image:none}}";
  document.head.appendChild(css);
  // a dropdown in place of the text box: same font, as wide as the cell allows
  function toSelect(input) {
    if (!input) return null;
    var cs = getComputedStyle(input), td = input.parentNode, sel = document.createElement("select");
    var room = td.getBoundingClientRect().right - input.getBoundingClientRect().left - 6;
    sel.className = "cb-sel";
    sel.style.cssText = "font-family:" + cs.fontFamily + ";font-size:" + cs.fontSize + ";font-weight:" + cs.fontWeight +
      ";color:" + cs.color + ";width:" + Math.max(input.offsetWidth, Math.floor(room)) + "px;height:" +
      Math.max(22, input.offsetHeight) + "px;border:none;border-bottom:" + cs.borderBottomWidth + " " +
      cs.borderBottomStyle + " " + cs.borderBottomColor + ";text-align:" + cs.textAlign + ";text-align-last:" + cs.textAlign;
    td.replaceChild(sel, input);
    return sel;
  }
  var lineSel = toSelect(f.line), monthSel = toSelect(f.month), yearSel = toSelect(f.year);
  var now = new Date(), Y = now.getFullYear(), M = now.getMonth();
  function two(n) { return (n < 10 ? "0" : "") + n; }
  if (monthSel && yearSel) {
    monthSel.innerHTML = MONTHS.map(function (m, i) { return '<option value="' + two(i + 1) + '">' + m + "</option>"; }).join("");
    yearSel.innerHTML = [Y, Y - 1].map(function (y) { return '<option value="' + y + '">' + y + "</option>"; }).join("");
    monthSel.value = two(M + 1); yearSel.value = String(Y);
  } else if (monthSel) {
    var h = "";
    for (var yy = Y; yy >= Y - 1; yy--) for (var mm = 11; mm >= 0; mm--)
      h += '<option value="' + yy + "-" + two(mm + 1) + '">' + MONTHS[mm] + " " + yy + "</option>";
    monthSel.innerHTML = h; monthSel.value = Y + "-" + two(M + 1);
  }
  if (lineSel) lineSel.innerHTML = '<option value="">Select line</option>';
  function month() {
    if (monthSel && yearSel) return yearSel.value + "-" + monthSel.value;
    return monthSel ? monthSel.value : "";
  }
  function setMonth(ym) {
    if (!ym || !/^\\d{4}-\\d{2}$/.test(ym)) return;
    if (monthSel && yearSel) {
      if (![].some.call(yearSel.options, function (o) { return o.value === ym.slice(0, 4); }))
        yearSel.insertAdjacentHTML("beforeend", '<option value="' + ym.slice(0, 4) + '">' + ym.slice(0, 4) + "</option>");
      yearSel.value = ym.slice(0, 4); monthSel.value = ym.slice(5, 7);
    } else if (monthSel) {
      if (![].some.call(monthSel.options, function (o) { return o.value === ym; }))
        monthSel.insertAdjacentHTML("beforeend", '<option value="' + ym + '">' + MONTHS[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4) + "</option>");
      monthSel.value = ym;
    }
  }
  function sel() { return { line_id: lineSel ? lineSel.value : "", month: month() }; }
  function tell() { try { window.parent.postMessage({ type: "cb-select", line_id: sel().line_id, month: sel().month }, "*"); } catch (x) {} }
__SEL_FIT__
  function fitAll() { [lineSel, monthSel, yearSel].forEach(selFit); }
  [lineSel, monthSel, yearSel].forEach(function (s) { if (s) s.addEventListener("change", function () { selFit(s); tell(); }); });
  function buildLine(lines, pick) {
    if (!lineSel) return;
    var keep = pick != null ? String(pick) : lineSel.value, zone = null;
    var html = '<option value="">Select line</option>';
    lines.forEach(function (l) {
      var z = l.zone_name || "No zone";
      if (z !== zone) { html += (zone === null ? "" : "</optgroup>") + '<optgroup label="' + z.replace(/"/g, "&quot;") + '">'; zone = z; }
      html += '<option value="' + l.line_id + '">' + String(l.line_name || "").replace(/</g, "&lt;") + "</option>";
    });
    lineSel.innerHTML = html + (zone === null ? "" : "</optgroup>");
    lineSel.value = keep;
    if (lineSel.value !== keep) lineSel.value = "";
  }
  // status note in the toolbar (screen only, like the toolbar)
  var bar = document.querySelector(".toolbar > div"), note = document.createElement("span");
  note.style.cssText = "margin-left:14px;font-size:12px;font-weight:600;color:#475569";
  if (bar) bar.appendChild(note);
  window.cbNote = function (t) { note.textContent = t || ""; };
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-data") return;
    buildLine(Array.isArray(e.data.lines) ? e.data.lines : [], e.data.line_id);
    setMonth(e.data.month);
    fitAll();
    if (typeof window.cbOnData === "function") window.cbOnData(e.data, sel());
  });
  // Save PDF file name: "<sheet> - <line> - <Mon YYYY>"
  window.cbPdfName = function () {
    var ln = lineSel && lineSel.value ? lineSel.options[lineSel.selectedIndex].text : "";
    var m = month(), mo = /^\\d{4}-\\d{2}$/.test(m) ? MONTHS[+m.slice(5, 7) - 1] + " " + m.slice(0, 4) : "";
    return [CFG.title, window.cbTitleExtra || "", ln, mo].filter(Boolean).join(" - ");
  };
})();
</script>
"""

# Operator Status (2026-11-06): rows and day marks from Shift Allocation
# (GET /api/control-board/operator-status, fetched by the Control Board and
# posted in as cb-data.sheet).  Two sheets per line and month, one per shift
# crew, shown one under the other on the Control Board (Sheet 1 / Sheet 2 — no
# shift written: a crew's shift changes every week).  The crew at the start of
# the month comes first, later changes are added below and the earlier operator
# stays; their mark for the day changes.  Marks = the sheet's legend only, for
# now ○ = on the line that day (operator: "apni taraf se add mat kar"; which
# legend mark applies when comes later).  The legend, help text and click cycle
# stay as drawn.  More operators than the 14 printed rows: rows are added (the
# sheet grows), back to 14 for a smaller crew.
OPS_SCRIPT = """
<script>
/* MES Control Board: Operator Status rows and marks from Shift Allocation. */
(function () {
  var table = document.getElementById("operatorTable");
  if (!table) return;
  var MIN_ROWS = 14, GREY = "#64748b";
  var COL = {};                           // marks keep the sheet's black; carried days grey
  // 2026-11-10 (operator: entries too small): PROCESS gets the room it needs
  // (115 -> 142 px), taken from S.NO. (65 -> 48) and EMP. CODE (95 -> 85).
  var cols = table.querySelectorAll("col");
  if (cols.length >= 5) { cols[0].style.width = "48px"; cols[1].style.width = "85px"; cols[3].style.width = "142px"; }
  // legend rows (bigger, black text in OPS_STYLE)
  [].forEach.call(table.querySelectorAll("td"), function (td) {
    var t = td.textContent.trim();
    if (t === "[ STATUS ]") {
      td.parentNode.classList.add("cb-legend");
      if (td.parentNode.nextElementSibling) td.parentNode.nextElementSibling.classList.add("cb-legend");
    }
    if (t === "( More than 3 days )") td.classList.add("cb-legend-note");
  });
  function rows() {
    return [].slice.call(table.rows).filter(function (r) { return r.querySelector('td.status-cell[onclick^="cycleStatus"]'); });
  }
  var start = rows();
  if (!start.length) return;
  var tmpl = start[0].cloneNode(true);
  var meas = document.createElement("canvas").getContext("2d");
  function textW(cs, size, text) { meas.font = cs.fontWeight + " " + size + "px " + cs.fontFamily; return meas.measureText(text).width; }
  // long names / processes: a smaller font on one line (down to 3 px below the
  // sheet's 13 px), else two lines in a text area (process names like "Lower
  // Rail Grease & Bar Coding M/c") at 12 px or less, never below 9 px.
  function fit(input, text) {
    input.style.fontSize = "";
    var cs = getComputedStyle(input),
        w = input.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0) - 2,
        base = parseFloat(cs.fontSize) || 14, size = base;
    while (size > base - 3 && textW(cs, size, text) > w) size -= 0.5;
    if (textW(cs, size, text) <= w) { input.style.fontSize = size < base ? size + "px" : ""; return; }
    size = Math.min(base - 1, 12);       // two lines must fit the 32 px row in the PDF too
    while (size > 9 && textW(cs, size, text) > 1.8 * w) size -= 0.5;
    var ta = document.createElement("textarea");
    ta.className = input.className + " cb-wrap"; ta.value = text; ta.title = text; ta.rows = 2;
    ta.style.cssText = "resize:none;overflow:hidden;white-space:normal;line-height:1.15;font-size:" + size +
      "px;padding:" + Math.max(1, Math.round((input.offsetHeight - 2.3 * size) / 2)) + "px 4px 0;height:" + input.offsetHeight + "px";
    input.parentNode.replaceChild(ta, input);
  }
  function setRows(n) {
    var rs = rows(), want = Math.max(MIN_ROWS, n);
    while (rs.length < want) { var last = rs[rs.length - 1]; last.parentNode.insertBefore(tmpl.cloneNode(true), last); rs = rows(); }
    while (rs.length > want) { var r = rs[rs.length - 2]; r.parentNode.removeChild(r); rs = rows(); }
    rs.forEach(function (r, i) { r.cells[0].textContent = String(i + 1); });
    return rs;
  }
  function clearRow(r) {
    [].slice.call(r.querySelectorAll("textarea.cb-wrap")).forEach(function (ta) {
      var el = document.createElement("input");
      el.type = "text"; el.className = ta.className.replace(/\\s*cb-wrap/, "");
      ta.parentNode.replaceChild(el, ta);
    });
    [].slice.call(r.querySelectorAll("input")).forEach(function (el) { el.value = ""; el.title = ""; el.style.fontSize = ""; });
    [].slice.call(r.querySelectorAll("td.status-cell")).forEach(function (td) { td.textContent = ""; td.title = ""; td.style.color = ""; });
  }
  function fill(sd) {
    var ops = (sd && sd.operators) || [], rs = setRows(ops.length);
    rs.forEach(function (r, i) {
      clearRow(r);
      var o = ops[i];
      if (!o) return;
      var c = r.cells, ins = [1, 2, 3, 4].map(function (k) { return c[k].querySelector("input"); });
      [o.code, o.name, o.process, ""].forEach(function (v, k) {   // START DAY left blank (operator)
        if (!ins[k]) return;
        ins[k].value = v || ""; ins[k].title = v || "";
        if (k === 1 || k === 2) fit(ins[k], v || "");
      });
      Object.keys(o.days || {}).forEach(function (k) {
        var v = o.days[k], td = c[4 + Number(k)];
        if (!td || !v) return;
        td.textContent = v[0]; td.title = v[1] || "";
        td.style.color = v[2] ? GREY : (COL[v[0]] || "#000");
      });
    });
    return ops.length;
  }
  window.cbOnData = function (d, sel) {
    var sd = d.sheet;
    if (!sel.line_id) { fill(null); window.cbNote("Select a line to load MES data."); return; }
    if (d.loading) { window.cbNote("Loading MES data\\u2026"); return; }
    window.cbTitleExtra = d.sheet_no ? "Sheet " + d.sheet_no : "";
    if (sd && String(sd.line_id) === sel.line_id && sd.month === sel.month) {
      var n = fill(sd), grey = [].some.call(table.querySelectorAll("td.status-cell"), function (td) { return td.style.color && td.textContent && td.style.color !== "rgb(0, 0, 0)"; });
      window.cbNote(n ? "MES data: " + n + " operator" + (n === 1 ? "" : "s") + " from Shift Allocation" +
                        (grey ? " \u00b7 grey \u25cb = allocation not saved that day, crew of the same week" : "")
                      : "No crew for this sheet in Shift Allocation this month.");
    } else if (d.error) {
      fill(null); window.cbNote(d.error);
    }
  };
  // Clear keeps the line and month; MES rows come back when either is picked again
  window.resetSheet = function () {
    if (!confirm("Clear all entries and status marks? Line and month stay.")) return;
    rows().forEach(clearRow);
    [].slice.call(table.querySelectorAll("input.cell-input")).forEach(function (el) { el.value = ""; el.title = ""; el.style.fontSize = ""; });
    [].slice.call(table.querySelectorAll(".status-cell")).forEach(function (td) { td.textContent = ""; td.title = ""; td.style.color = "#000"; });
    setRows(0);
  };
})();
</script>
"""
# 2026-11-10 — 4M Change Control Sheet SAVED (operator spec, 10-Nov):
#   * every RED circle (A / B block, any row, any day) = one row of "4M CHANGE
#     DETAILS": Date "DD-MM-YYYY (A)", date order, A before B, as many rows as
#     red circles (the 12 printed rows grow when needed);
#   * everything in CAPITALS; Man / Machine / Method / Material / Unexpected
#     Change Details = ONE column per row (typing in another clears the first);
#   * Name of Supervisor (Shift Allocation leader) and OK / NG Qty (at shift
#     end) come from MES, read-only;
#   * Product Details, Action Taken, Quality Result and Status are compulsory:
#     empty ones are tinted, and a darker tint + red date once the shift ended
#     (= pending: alarm + Shift Compile will not close that shift).
# Data: the Control Board posts cb-data {m4:true, sheet4m:<GET /api/control-board/4m>};
# every circle click / cell edit is posted back as "cb-4m-save" and the
# Control Board saves it with the user's login ("cb-4m-ack" comes back).
# Opened on its own (no Control Board) the sheet behaves as drawn.
FOUR_STYLE = """
<style>
/* MES Control Board: 4M Change Control Sheet (saved) */
#main4MSheet .circle-badge.cb-off { visibility: hidden; pointer-events: none; }
#main4MSheet textarea.cb-ta { height: 34px; min-height: 0; resize: none; overflow: hidden; line-height: 1.15;
  padding: 2px 4px; white-space: pre-wrap; word-break: break-word; color: #000; }
#main4MSheet tr.cb-4m-row .cell-input { text-transform: uppercase; color: #000; }
#main4MSheet input.cb-auto { font-weight: 600; cursor: default; }
#main4MSheet input.cb-auto:focus { background: transparent; }
#main4MSheet tr.cb-4m-row td.cb-miss { background: #fff1f2; }
#main4MSheet .cb-atend::placeholder { color: #94a3b8; font-style: italic; }   /* 2026-12-03: MES fills at the shift end */
@media print { #main4MSheet .cb-atend::placeholder { color: transparent !important; } }
#main4MSheet tr.cb-4m-row.cb-pend td.cb-miss { background: #fecaca; }
#main4MSheet tr.cb-4m-fill .status-square { cursor: default; }
#main4MSheet tr.cb-4m-fill .cell-input:focus { background: transparent; }
#main4MSheet td.cb-dwrap { padding: 0; border-left: none; border-right: none; position: relative; }
#main4MSheet table.cb-days { position: absolute; top: 0; left: 0; width: 100%; height: 100%; table-layout: fixed;
  border-collapse: collapse; border: none; background: transparent; }
#main4MSheet table.cb-days td { border-top: none !important; border-bottom: none !important; border-right: none !important;
  border-left: 1px solid #000 !important; }
#main4MSheet table.cb-days td:first-child { border-left: none !important; }
#main4MSheet table.cb-days td.cb-dhide { display: none; }
#main4MSheet table.cb-days td.cb-dhead { cursor: pointer; }
#main4MSheet table.cb-days td.cb-dhead:hover { filter: brightness(.93); }
#main4MSheet table.cb-days td.cb-dsel.cb-screen { background: #1e40af !important; color: #fff; }
#main4MSheet table.cb-days td.cb-today.cb-screen { background: #fff7cc !important; }
#main4MSheet .circle-badge.cb-lock { cursor: not-allowed; }
#main4MSheet .circle-badge.cb-lock:hover { transform: none; }
#main4MSheet tr.cb-4m-row.cb-fhide.cb-screen { display: none; }
#main4MSheet tr.cb-4m-row.cb-ro .cell-input { cursor: default; }
#main4MSheet tr.cb-4m-row.cb-ro .cell-input:focus { background: transparent; }
#main4MSheet tr.cb-4m-row.cb-ro .status-square { cursor: default; }
/* 2026-12-18: Status opens once Product Details, Action Taken and Quality Result are filled, until 12:00 of the
   next working day (screen only: the PDF / print show the box as it is) */
#main4MSheet tr.cb-4m-row td.cb-stlock.cb-screen .status-square { opacity: .35; cursor: not-allowed; }
#main4MSheet tr.cb-4m-row.cb-ro td.cb-ston .status-square { cursor: pointer; }
#main4MSheet tr.cb-4m-row td.cb-qopen { background: #fffbe6; }
#main4MSheet tr.cb-4m-row td.cb-qopen .cell-input { cursor: text; }
#main4MSheet tr.cb-4m-row td.cb-qopen .cell-input:focus { background: #fff9c4; }
/* 2026-11-13: rows filled from a breakdown slip (TOOL BREAKAGE / M/C B/D) */
#main4MSheet tr.cb-4m-row td.cb-slip.cb-screen { background: #fff7ed; }
#main4MSheet tr.cb-4m-row td.cb-slip.cb-screen .cell-input { cursor: pointer; color: #000; }
#main4MSheet tr.cb-4m-row td.cb-slip.cb-screen .cell-input:focus { background: transparent; }
</style>
"""
FOUR_SCRIPT = """
<script>
/* MES Control Board: 4M Change Control Sheet saved — red circles -> detail rows. */
(function () {
  var tbody = document.getElementById("tbody4M");
  if (!tbody) return;
  var PMAP = { "MAN": "MAN", "MATERIAL": "MATERIAL", "MACHINE": "MACHINE", "METHOD": "METHOD",
               "TOOL BREAKAGE / M/C B/D": "TOOL_BREAKAGE", "POWER FAILURE": "POWER_FAILURE",
               "OPERATOR ON UNPLANNED LEAVE": "UNPLANNED_LEAVE" };
  var CHG = ["MAN", "MACHINE", "METHOD", "MATERIAL", "UNEXPECTED"];       // detail cells 1..5
  var TXT = { 6: "product", 7: "action_taken", 8: "quality_result", 12: "manager" };
  var QTY = { 9: "ok_qty", 10: "ng_qty" }, QF = { ok_qty: 9, ng_qty: 10 };
  var REQ = { product: 6, action_taken: 7, quality_result: 8, status: 13 };
  function norm(t) { return String(t || "").replace(/\\s+/g, " ").trim().toUpperCase(); }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function note(t) { if (window.cbNote) window.cbNote(t); }

  // 2026-11-10 (operator): the day columns of the circle grid follow the
  // month — a 28 / 30-day month spreads its days over the full width instead of
  // leaving 29-31 blank.  The details table below shares the sheet's column grid
  // (Manager / Status sit on the day 29-31 columns), so the grid stays: each
  // shift-header / circle row gets its 31 day cells moved into one inner table
  // (colspan 31) whose visible cells share the width equally.
  var dayRows = [], headRows = [];
  function wrapDays(tr, isHead) {
    var cells = [].slice.call(tr.cells, 1);
    if (cells.length !== 31) return;
    var wrap = document.createElement("td");
    wrap.colSpan = 31;
    wrap.className = "cb-dwrap";
    ["bt-m", "bb-m", "bg-ashift", "bg-bshift"].forEach(function (c) { if (cells[0].classList.contains(c)) wrap.classList.add(c); });
    var t = document.createElement("table"), r = t.insertRow();
    t.className = "cb-days";
    cells.forEach(function (td) { r.appendChild(td); });
    wrap.appendChild(t);
    tr.appendChild(wrap);
    dayRows.push(cells);
    if (isHead) {
      headRows.push(cells);
      cells.forEach(function (td, i) {
        td.classList.add("cb-dhead");
        td.title = "Show only this date in 4M CHANGE DETAILS";
        td.addEventListener("click", function () { setFilter(i + 1); });
      });
    }
  }
  var lastDays = 31;
  function layoutDays(n) {
    if (!(n >= 28 && n <= 31) || n === lastDays) return;
    lastDays = n;
    dayRows.forEach(function (cells) { cells.forEach(function (td, i) { td.classList.toggle("cb-dhide", i >= n); }); });
  }
  // circles: shift block, row and day of each
  var circles = [], shift = null;
  [].slice.call(tbody.rows).forEach(function (tr) {
    var c0 = tr.cells[0], t = norm(c0 && c0.textContent);
    if (t === "A SHIFT" || t === "B SHIFT") { shift = t.charAt(0); wrapDays(tr, true); return; }
    var p = c0 && c0.classList.contains("param-col") ? PMAP[t] : null;
    if (!p || !shift) return;
    [].forEach.call(tr.querySelectorAll(".circle-badge"), function (el, i) {
      el.setAttribute("data-shift", shift); el.setAttribute("data-param", p); el.setAttribute("data-day", String(i + 1));
      circles.push(el);
    });
    wrapDays(tr);
  });
  // detail rows: the printed rows between the column header and LEGENDS
  var head = null, legend = null;
  [].forEach.call(tbody.rows, function (tr) {
    var t = norm(tr.textContent);
    if (!head && t.indexOf("MAN CHANGE DETAILS") >= 0) head = tr;
    else if (head && !legend && t.indexOf("LEGENDS") === 0) legend = tr;
  });
  if (!head || !legend || !circles.length) return;
  var printed = [];
  for (var r0 = head.nextElementSibling; r0 && r0 !== legend; r0 = r0.nextElementSibling) printed.push(r0);
  if (!printed.length) return;
  var MIN_ROWS = printed.length;
  var tpl = printed[0].cloneNode(true);
  [].forEach.call(tpl.cells, function (td) { td.classList.remove("bb-m"); });

  var on = false, cur = { line_id: "", month: "", days: 31, key: "", current: null };
  // 2026-11-10 (operator): a click on a date in the A / B SHIFT row shows only
  // that date's rows below (both shifts); "Clear filter" or a second click shows all
  var filterDay = 0;
  var fbar = document.querySelector(".toolbar > div:last-child"), flab = null, fbtn = null;
  if (fbar) {
    flab = document.createElement("span");
    flab.style.cssText = "font-size:12px;font-weight:600;color:#1e40af;margin-right:8px;display:none";
    fbtn = document.createElement("button");
    fbtn.type = "button"; fbtn.textContent = "Clear filter"; fbtn.disabled = true;
    fbtn.style.display = "none";
    fbtn.addEventListener("click", function () { setFilter(0); });
    fbar.insertBefore(fbtn, fbar.firstChild);
    fbar.insertBefore(flab, fbtn);
  }
  function setFilter(d) {
    if (!on) return;
    filterDay = d && d !== filterDay && d <= cur.days ? d : 0;
    applyFilter();
  }
  function applyFilter() {
    if (filterDay > cur.days) filterDay = 0;
    headRows.forEach(function (cells) {
      cells.forEach(function (td, i) { td.classList.toggle("cb-dsel", i + 1 === filterDay); td.classList.add("cb-screen"); });
    });
    var shown = 0;
    rows.forEach(function (r) {
      var hide = filterDay && +String(r.d.date).slice(8, 10) !== filterDay;
      r.tr.classList.toggle("cb-fhide", !!hide); r.tr.classList.add("cb-screen");
      if (!hide) shown++;
    });
    if (flab) {
      flab.style.display = filterDay ? "" : "none";
      flab.textContent = filterDay ? "Showing " + two(filterDay) + "-" + cur.month.slice(5, 7) + "-" + cur.month.slice(0, 4)
        + ": " + (shown ? shown + " row(s)" : "no 4M change") : "";
    }
    if (fbtn) { fbtn.disabled = !filterDay; fbtn.style.display = on ? "" : "none"; }
  }
  var rows = [], pendingMarks = {}, markFrom = {}, markSending = {}, waiting = {}, seq = 0;

  function daysIn(m) { return /^\\d{4}-\\d{2}$/.test(m || "") ? new Date(+m.slice(0, 4), +m.slice(5, 7), 0).getDate() : 31; }
  function ckey(el) { return el.getAttribute("data-shift") + "|" + el.getAttribute("data-param") + "|" + el.getAttribute("data-day"); }
  function post(msg, local) {
    msg.type = "cb-4m-save"; msg.seq = ++seq; msg.line_id = cur.line_id;
    local.kind = msg.kind; waiting[msg.seq] = local;
    try { window.parent.postMessage(msg, "*"); } catch (x) {}
    note("Saving…");
  }

  // ── circles ───────────────────────────────────────────────────────────
  function paintCircles(marks) {
    layoutDays(cur.days);
    var c = cur.current, cday = c && String(c.date).slice(0, 7) === cur.month ? +String(c.date).slice(8, 10) : 0;
    circles.forEach(function (el) {
      var d = +el.getAttribute("data-day");
      var live = on && !!cday && d === cday && el.getAttribute("data-shift") === c.shift;
      // admin: any circle up to today; a future day never (2026-11-14)
      var fut = !!cur.today && cur.month + "-" + (d < 10 ? "0" : "") + d > cur.today;
      // 2026-11-28: a rejected week's days (back to the line leader) open again until it is sent again
      var back = (cur.reopen || []).indexOf(d) >= 0;
      el.classList.toggle("cb-lock", on && !live && (fut || (!cur.admin && !back)));
      var td = el.closest("td");
      if (td) { td.classList.toggle("cb-today", live); td.classList.add("cb-screen"); }
      el.classList.toggle("cb-off", d > cur.days);
      var k = ckey(el);
      if (pendingMarks.hasOwnProperty(k)) return;            // a click still being saved
      var m = marks && marks[el.getAttribute("data-shift")];
      var st = (d <= cur.days && m && m[el.getAttribute("data-param")] && m[el.getAttribute("data-param")][String(d)]) || "blank";
      el.setAttribute("data-state", st);
    });
  }
  // one save per circle at a time: quick clicks (green -> red) send the latest state after the ack
  function sendMark(el) {
    var k = ckey(el);
    if (markSending.hasOwnProperty(k)) return;
    var st = pendingMarks[k];
    markSending[k] = st;
    post({ kind: "mark", date: cur.month + "-" + two(+el.getAttribute("data-day")),
           shift: el.getAttribute("data-shift"), param: el.getAttribute("data-param"), state: st },
         { ckey: k, el: el, state: st });
  }
  var origCircle = window.toggleCircle;
  window.toggleCircle = function (el) {
    if (!on && cur.key) return;                         // MES sheet still loading
    if (!on) return origCircle(el);
    if (!cur.line_id) { note("Select a line first"); return; }
    if (el.classList.contains("cb-off")) return;
    if (el.classList.contains("cb-lock")) {
      var dd = +el.getAttribute("data-day");
      if (cur.today && cur.month + "-" + (dd < 10 ? "0" : "") + dd > cur.today) { note("Future dates cannot be marked"); return; }
      note(cur.current ? "Only the running shift can be marked: " + cur.current.label
                       : "No shift is running now: circles can be marked during the shift and up to 15 min after it");   // 3-Dec
      return;
    }
    var k = ckey(el);
    if (!pendingMarks.hasOwnProperty(k)) markFrom[k] = el.getAttribute("data-state");
    origCircle(el);
    pendingMarks[k] = el.getAttribute("data-state");
    sendMark(el);
  };

  // ── detail rows ───────────────────────────────────────────────────────
  function newRow() {
    var tr = tpl.cloneNode(true), c = tr.cells;
    [1, 2, 3, 4, 5, 6, 7, 8, 12].forEach(function (i) {
      var inp = c[i] && c[i].querySelector("input");
      if (!inp) return;
      var ta = document.createElement("textarea");
      ta.className = "cell-input left-input cb-ta"; ta.rows = 2; ta.spellcheck = false;
      c[i].replaceChild(ta, inp);
    });
    [0, 11].forEach(function (i) {
      var inp = c[i] && c[i].querySelector("input");
      if (inp) { inp.readOnly = true; inp.tabIndex = -1; inp.classList.add("cb-auto"); }
    });
    // 2026-11-12 (operator): OK / NG Qty typed by the user (the parts checked
    // after the change), open from 15 min before to 15 min after the shift end
    [9, 10].forEach(function (i) {
      var inp = c[i] && c[i].querySelector("input");
      if (inp) { inp.readOnly = true; inp.tabIndex = -1; inp.inputMode = "numeric"; inp.classList.add("cb-qty"); }
    });
    c[0].classList.add("cb-date");
    return tr;
  }
  function field(tr, i) { return tr.cells[i] && tr.cells[i].querySelector("textarea, input"); }
  // long text: smaller font first (down to 9 px), then the row grows — nothing is cut off
  function fit(ta) {
    if (!ta || ta.tagName !== "TEXTAREA") return;
    ta.style.fontSize = ""; ta.style.height = "";
    var base = parseFloat(getComputedStyle(ta).fontSize) || 12, s = base;
    while (s > 9 && ta.scrollHeight > ta.clientHeight + 1) { s -= 0.5; ta.style.fontSize = s + "px"; }
    if (ta.scrollHeight > ta.clientHeight + 1) ta.style.height = (ta.scrollHeight + 2) + "px";
  }
  function upper(el) {
    var a = el.selectionStart, b = el.selectionEnd, v = el.value.toUpperCase();
    if (v !== el.value) { el.value = v; try { el.setSelectionRange(a, b); } catch (x) {} }
  }
  function statusOf(tr) {
    var sq = tr.cells[13] && tr.cells[13].querySelector(".status-square");
    var v = sq ? sq.getAttribute("data-state") : "";
    return v === "returned" ? "RETURNED" : v === "not-returned" ? "NOT_RETURNED" : "";
  }
  function markMissing(row) {
    var miss = 0, ae = Array.isArray(row.d.auto_at_end) ? row.d.auto_at_end : [];
    Object.keys(REQ).forEach(function (f) {
      var i = REQ[f], v = f === "status" ? statusOf(row.tr) : (field(row.tr, i) || {}).value;
      var empty = !String(v || "").trim();
      if (empty && ae.indexOf(f) >= 0) empty = false;    // 2026-12-03: MES fills it at the shift end
      row.tr.cells[i].classList.toggle("cb-miss", empty);
      if (empty) miss++;
    });
    row.tr.classList.toggle("cb-pend", !!(row.d.shift_ended && miss));
    stLock(row);
    return miss;
  }
  // 2026-12-18 (operator): Status opens only when the boxes before it are filled (as shown: typed, from the note /
  // slip, or the MES value; "Ok/ng qty required" too, 0 = filled), and stays open until 12:00 of the next working
  // day (st_open / st_to from MES)
  var ST_NEED = [[6, "Product Details"], [7, "Action Taken"], [8, "Quality Result"], [9, "OK Qty"], [10, "NG Qty"]];
  function andList(a) { return a.length === 1 ? a[0] : a.slice(0, -1).join(", ") + " and " + a[a.length - 1]; }
  function stWhy(row) {
    var d = row.d;
    if (!("st_open" in d ? d.st_open : d.editable)) {
      return d.st_to ? "Status could be marked until " + dmhm(d.st_to) + " (12:00 of the next working day)"
                     : "Only today's entries can be changed: earlier days are locked";
    }
    var need = ST_NEED.filter(function (p) { return !String((field(row.tr, p[0]) || {}).value || "").trim(); })
                      .map(function (p) { return p[1]; });
    if (!need.length) return "";
    var atEnd = [[8, "Quality Result"], [9, "OK Qty"]].filter(function (p) {
      var el = field(row.tr, p[0]);
      return need.indexOf(p[1]) >= 0 && el && el.classList.contains("cb-atend");
    }).map(function (p) { return p[1]; });
    return "Fill " + andList(need) + " first: Status opens when they are filled" +
           (atEnd.length ? " (MES fills " + andList(atEnd) + " at the shift end)" : "");
  }
  function stLock(row) {
    var td = row.tr.cells[13];
    if (!td) return;
    var why = stWhy(row);
    td.classList.add("cb-screen");
    td.classList.toggle("cb-stlock", !!why);
    td.classList.toggle("cb-ston", !why);
    var sq = td.querySelector(".status-square"), t0;
    if (sq && !sq.hasAttribute("data-t0")) sq.setAttribute("data-t0", sq.title || "");
    t0 = sq ? sq.getAttribute("data-t0") : "";
    td.title = "";
    if (sq) sq.title = why || (t0 + (!row.d.editable && row.d.st_to ? " (open until " + dmhm(row.d.st_to) + ")" : ""));
  }
  function setAuto(row) {
    var d = row.d, c = row.tr;
    field(c, 0).value = d.label || "";
    field(c, 11).value = d.supervisor || "";
    field(c, 11).title = d.supervisor ? "" : "Line leader from Shift Allocation (not saved yet)";
  }
  function hm(t) { return String(t || "").slice(11, 16); }
  function dmhm(t) { t = String(t || ""); return t.slice(8, 10) + "-" + t.slice(5, 7) + " " + t.slice(11, 16); }
  // 2026-12-16 (operator): NG Qty is open from 15 min before the shift end until 12:00 of the next working day
  function ngOpen(d) { return "ng_open" in d ? !!d.ng_open : !!d.qty_open; }
  function qtyTip(d, f) {
    if (f === "ng_qty" && d.ng_from) {
      return d.ng_open ? "Type the NG parts (open until " + dmhm(d.ng_to) + ")"
        : "NG Qty can be filled from " + dmhm(d.ng_from) + " (15 min before the shift end) until " + dmhm(d.ng_to) +
          " (12:00 of the next working day)";
    }
    if (!d.qty_from) return "OK / NG Qty: no shift timing for this line";
    return d.qty_open ? "Type the OK / NG parts checked after the change (open until " + hm(d.qty_to) + ")"
      : "OK / NG Qty can be filled from " + hm(d.qty_from) + " to " + hm(d.qty_to) +
        " only (15 min before to 15 min after the shift end)";
  }
  function setEditable(row, i, v) {          // MES value into a cell the user is not editing
    var el = field(row.tr, i);
    if (!el || el === document.activeElement) return;
    el.value = v || ""; fit(el);
  }
  function fillRow(row, keepDirty) {
    var d = row.d;
    setAuto(row);
    row.tr.classList.toggle("cb-ro", !d.editable);
    [].forEach.call(row.tr.querySelectorAll("textarea"), function (ta) { ta.readOnly = !d.editable; ta.tabIndex = d.editable ? 0 : -1; });
    // 2026-11-13: a breakdown-slip row — the change text comes from the slip
    // (read-only; a click opens the slip), Product / Action Taken start from it
    // 2026-11-17: a Change Information Note row (new / training / other-line
    // operator) — MAN details from the note (a click opens it); Product, Action
    // Taken, Quality Result and OK / NG Qty from the note once it holds them
    var sl = d.slip || null, cn = d.cin || null;
    for (var ci = 1; ci <= 5; ci++) {
      var cel = row.tr.cells[ci], cta = field(row.tr, ci);
      if (!cel) continue;
      cel.classList.toggle("cb-slip", (!!sl && ci === 5) || (!!cn && ci === 1)); cel.classList.add("cb-screen");
      if ((sl || cn) && cta) { cta.readOnly = true; cta.tabIndex = -1; }
    }
    if (row.tr.cells[5]) row.tr.cells[5].title = sl ? "Breakdown slip " + sl.no + (sl.stage ? " (" + stageText(sl.stage) + ")" : "")
                                                         + ": click to open the slip" : "";
    if (row.tr.cells[1]) row.tr.cells[1].title = cn ? "Change Information Note " + cn.no + " (" + (cn.status_text || "") + ")"
                                                         + ": click to open the note" : "";
    var fromTxt = cn ? "From the Change Information Note: change it there" : "From the breakdown slip: cannot be changed";
    [6, 7, 8].forEach(function (i) {
      var au = !!(d.auto && d.auto[TXT[i]]), cel = row.tr.cells[i];
      if (!cel) return;
      cel.classList.toggle("cb-autov", au); cel.classList.add("cb-screen");
      cel.title = au ? fromTxt : "";
      // 2026-11-13 (operator): data that comes automatically is frozen
      var ta6 = field(row.tr, i);
      if (au && ta6) { ta6.readOnly = true; ta6.tabIndex = -1; }
    });
    if (!(keepDirty && row.dirty.change))
      CHG.forEach(function (col, j) { setEditable(row, j + 1, d.change_col === col ? d.change_text : ""); });
    Object.keys(TXT).forEach(function (i) { if (!(keepDirty && row.dirty[TXT[i]])) setEditable(row, +i, d[TXT[i]]); });
    var qo0 = !!d.qty_open;
    Object.keys(QTY).forEach(function (i) {
      var el = field(row.tr, +i);
      if (!el) return;
      var qau = !!(d.auto && d.auto[QTY[i]]), qo = (QTY[i] === "ng_qty" ? ngOpen(d) : qo0) && !qau;     // from the note: frozen
      el.readOnly = !qo; el.tabIndex = qo ? 0 : -1;
      el.title = qau ? ((d.auto_tip && d.auto_tip[QTY[i]]) || "From the Change Information Note (date-wise OK / NG): change it there") : qtyTip(d, QTY[i]);   // 2-Dec: MES OK Qty
      row.tr.cells[+i].classList.toggle("cb-qopen", qo);
      if (!(keepDirty && row.dirty[QTY[i]])) setEditable(row, +i, d[QTY[i]] == null ? "" : String(d[QTY[i]]));
    });
    // 2026-12-03 (operator): MES Quality Result / OK Qty arrive when the shift ends (the parts checked up to
    // the shift end); until then the box shows a grey hint and is not marked missing
    var ae = Array.isArray(d.auto_at_end) ? d.auto_at_end : [];
    [["quality_result", 8, "Fills at shift end"], ["ok_qty", 9, "At end"]].forEach(function (p) {
      var el = field(row.tr, p[1]);
      if (!el) return;
      var on = ae.indexOf(p[0]) >= 0;
      el.classList.toggle("cb-atend", on);
      if (on) { el.placeholder = p[2]; el.title = "MES fills this when the shift ends"; }
      else if (el.placeholder === p[2]) el.placeholder = "";
    });
    if (!(keepDirty && row.dirty.status)) {
      var sq = row.tr.cells[13].querySelector(".status-square");
      if (sq) sq.setAttribute("data-state", d.status === "RETURNED" ? "returned" : d.status === "NOT_RETURNED" ? "not-returned" : "blank");
    }
    markMissing(row);
    if (window.cbRowSign) try { window.cbRowSign(row); } catch (x) {}   // 2026-12-02: Name /Sign of Manager = a sign
  }
  function rowOf(tr) { for (var i = 0; i < rows.length; i++) if (rows[i].tr === tr) return rows[i]; return null; }
  function stageText(st) {
    return st === "PENDING_PRODUCTION" ? "production half not filled yet"
         : st === "PENDING_MAINTENANCE" ? "maintenance half not filled yet"
         : st === "COMPLETED" ? "completed" : String(st || "").toLowerCase();
  }
  function save(row, now) {
    clearTimeout(row.timer);
    var go = function () {
      if (row.inflight) return;                          // the ack sends what is still dirty
      var fields = {}, vers = {}, any = false;
      // OK / NG Qty are sent on their own (own time window): a refused Qty never holds back the text
      var qtyFirst = Object.keys(row.dirty).some(function (f) { return row.dirty[f] && QF[f]; });
      Object.keys(row.dirty).forEach(function (f) {
        if (!row.dirty[f] || !!QF[f] !== qtyFirst) return;
        any = true; vers[f] = row.ver[f];
        if (f === "change") {
          var col = null, text = "";
          CHG.forEach(function (c, j) { var v = field(row.tr, j + 1).value.trim(); if (v && !col) { col = c; text = v; } });
          fields.change = { col: col, text: text };
        } else if (f === "status") fields.status = statusOf(row.tr);
        else if (QF[f]) fields[f] = field(row.tr, QF[f]).value.trim();
        else { for (var i in TXT) if (TXT[i] === f) fields[f] = field(row.tr, +i).value.trim(); }
      });
      if (!any) return;
      row.inflight = true;
      post({ kind: "row", date: row.d.date, shift: row.d.shift, param: row.d.param,
             slip_key: row.d.slip_key || "", fields: fields },
           { row: row, vers: vers, qty: qtyFirst, vals: fields });
    };
    if (now) go(); else row.timer = setTimeout(go, 700);
  }
  function edit(row, f, now) {
    row.ver[f] = (row.ver[f] || 0) + 1; row.dirty[f] = true;
    markMissing(row); save(row, now);
  }
  function bind(tr, d) {
    var row = { d: d, tr: tr, ver: {}, dirty: {}, timer: null };
    tr.classList.add("cb-4m-row");
    CHG.forEach(function (col, j) {
      var ta = field(tr, j + 1);
      ta.addEventListener("input", function () {
        upper(ta);
        if (ta.value.trim()) CHG.forEach(function (c2, k) {                // one change column per row
          var o = field(tr, k + 1); if (k !== j && o.value) { o.value = ""; fit(o); }
        });
        fit(ta); edit(row, "change");
      });
      ta.addEventListener("blur", function () { if (row.dirty.change) save(row, true); });
    });
    Object.keys(TXT).forEach(function (i) {
      var ta = field(tr, +i), f = TXT[i];
      ta.addEventListener("input", function () { upper(ta); fit(ta); edit(row, f); });
      ta.addEventListener("blur", function () { if (row.dirty[f]) save(row, true); });
    });
    // 2026-11-13: say why a box cannot be typed in
    [].forEach.call(tr.querySelectorAll("textarea"), function (ta) {
      ta.addEventListener("click", function () {
        if (!ta.readOnly || !row.d) return;
        var ci = [].indexOf.call(tr.cells, ta.closest("td"));
        if (row.d.auto && row.d.auto[TXT[ci]]) note(row.d.cin ? "From the Change Information Note: change it there"
                                                              : "From the breakdown slip: it cannot be changed");
        else if (!row.d.editable) note("Only today's entries can be changed: earlier days are locked");
      });
    });
    Object.keys(QTY).forEach(function (i) {
      var el = field(tr, +i), f = QTY[i];
      if (!el) return;
      el.addEventListener("input", function () {
        var v = el.value.replace(/[^0-9]/g, "").slice(0, 5);
        if (v !== el.value) el.value = v;
        edit(row, f);
      });
      el.addEventListener("blur", function () { if (row.dirty[f]) save(row, true); });
      el.addEventListener("click", function () {
        if (el.readOnly) note(row.d.auto && row.d.auto[f] ? ((row.d.auto_tip && row.d.auto_tip[f]) || "From the Change Information Note (date-wise OK / NG): change it there")
                                                          : qtyTip(row.d, f));
      });
    });
    var slipCell = field(tr, 5);
    if (slipCell) slipCell.addEventListener("click", function () {
      var sl = row.d && row.d.slip;
      if (!sl) return;
      try { window.parent.postMessage({ type: "cb-slip-open", src: sl.src, id: sl.id, stage: sl.stage || "" }, "*"); } catch (x) {}
    });
    var manCell = field(tr, 1);                       // 2026-11-17: a note's row opens the note
    if (manCell) manCell.addEventListener("click", function () {
      var cn = row.d && row.d.cin;
      if (!cn) return;
      try { window.parent.postMessage({ type: "cb-cin-open", id: cn.id }, "*"); } catch (x) {}
    });
    rows.push(row);
    fillRow(row, false);
    return row;
  }
  function filler(tr) {
    tr.classList.add("cb-4m-fill");
    [].forEach.call(tr.querySelectorAll("textarea, input"), function (el) { el.readOnly = true; el.tabIndex = -1; });
  }
  var origSq = window.toggleStatusSquare;
  window.toggleStatusSquare = function (el) {
    if (!on) return origSq(el);
    var row = rowOf(el.closest("tr"));
    if (!row) return;                                   // rows come from red circles only
    var why = stWhy(row);                               // 2026-12-18: filled first, until 12:00 of the next working day
    if (why) { note(why); return; }
    origSq(el);
    edit(row, "status", true);
  };
  function focusInfo() {
    var a = document.activeElement, tr = a && a.closest && a.closest("tr"), row = tr && rowOf(tr);
    if (!row) return null;
    return { key: row.d.key, cell: [].indexOf.call(tr.cells, a.closest("td")),
             s: a.selectionStart, e: a.selectionEnd };
  }
  function renderRows(list, force) {
    list = list || [];
    var same = !force && rows.length === list.length && rows.every(function (r, i) { return r.d.key === list[i].key; });
    if (same) {
      rows.forEach(function (r, i) { r.d = list[i]; fillRow(r, true); });
      applyFilter();
      return;
    }
    var old = {}, fi = focusInfo();
    rows.forEach(function (r) { old[r.d.key] = r; });
    var cur_rows = [];
    for (var x = head.nextElementSibling; x && x !== legend; x = x.nextElementSibling) cur_rows.push(x);
    cur_rows.forEach(function (x) { x.parentNode.removeChild(x); });
    rows = [];
    var n = Math.max(MIN_ROWS, list.length + 1), made = [];   // always one free row below
    for (var i = 0; i < n; i++) {
      var tr = newRow();
      tbody.insertBefore(tr, legend);
      made.push(tr);
      if (i < list.length) {
        var row = bind(tr, list[i]), was = old[list[i].key];
        if (was) {                                         // keep edits not saved yet
          Object.keys(was.dirty).forEach(function (f) {
            if (!was.dirty[f]) return;
            row.dirty[f] = true; row.ver[f] = was.ver[f];
            if (f === "change") CHG.forEach(function (c, j) { field(tr, j + 1).value = field(was.tr, j + 1).value; fit(field(tr, j + 1)); });
            else if (f === "status") tr.cells[13].querySelector(".status-square").setAttribute("data-state",
              was.tr.cells[13].querySelector(".status-square").getAttribute("data-state"));
            else if (QF[f]) field(tr, QF[f]).value = field(was.tr, QF[f]).value;
            else for (var k in TXT) if (TXT[k] === f) { field(tr, +k).value = field(was.tr, +k).value; fit(field(tr, +k)); }
          });
          if (Object.keys(row.dirty).length) save(row, false);
          markMissing(row);
        }
      } else filler(tr);
    }
    [].forEach.call(made[made.length - 1].cells, function (td) { td.classList.add("bb-m"); });
    applyFilter();
    if (fi) rows.forEach(function (r) {
      if (r.d.key !== fi.key) return;
      var el = r.tr.cells[fi.cell] && r.tr.cells[fi.cell].querySelector("textarea");
      if (el) { el.focus(); try { el.setSelectionRange(fi.s, fi.e); } catch (y) {} }
    });
  }

  // ── MES hand-off ─────────────────────────────────────────────────────
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-4m-ack") return;
    var w = waiting[e.data.seq];
    delete waiting[e.data.seq];
    if (!w) return;
    if (w.kind === "mark") {
      delete markSending[w.ckey];
      if (!e.data.ok) {                                  // back to the last saved state
        w.el.setAttribute("data-state", markFrom[w.ckey] || "blank");
        delete pendingMarks[w.ckey]; delete markFrom[w.ckey];
      } else if (pendingMarks[w.ckey] !== w.state) sendMark(w.el);
      else { delete pendingMarks[w.ckey]; delete markFrom[w.ckey]; }
    } else {
      w.row.inflight = false;
      if (e.data.ok) Object.keys(w.vers).forEach(function (f) {
        if (w.qty) w.row.d[f] = w.vals[f] === "" ? null : +w.vals[f];
        if (w.row.ver[f] === w.vers[f]) w.row.dirty[f] = false;
      });
      else if (w.qty) Object.keys(w.vers).forEach(function (f) {      // refused Qty: back to the saved value
        if (w.row.ver[f] !== w.vers[f]) return;
        w.row.dirty[f] = false;
        var el = field(w.row.tr, QF[f]);
        if (el) el.value = w.row.d[f] == null ? "" : String(w.row.d[f]);
      });
      if ((e.data.ok || w.qty) && Object.keys(w.row.dirty).some(function (f) { return w.row.dirty[f]; })) save(w.row, true);
    }
    if (!e.data.ok) { note("Not saved: " + (e.data.error || "error")); return; }
    if (!Object.keys(waiting).length) {
      var t = new Date();
      note("Saved " + two(t.getHours()) + ":" + two(t.getMinutes()) + summary());
    }
  });
  function pendingNow() {           // ended shifts still missing a compulsory field (as on screen)
    return rows.filter(function (r) { return r.d.shift_ended && markMissing(r) > 0; }).length;
  }
  function summary() { var n = pendingNow(); return n ? " · " + n + " 4M change(s) pending" : ""; }
  window.cbOnData = function (data, s) {
    if (!data || !data.m4) return;
    var key = (s.line_id || "") + "|" + (s.month || "");
    var sh = data.sheet4m;
    if (!s.line_id) {
      on = true; cur = { line_id: "", month: s.month, days: daysIn(s.month), key: key, current: null };
      pendingMarks = {}; filterDay = 0; paintCircles(null); renderRows([], true); note("Select a line");
      return;
    }
    if (!sh || String(sh.line_id) !== String(s.line_id) || sh.month !== s.month) {
      if (key !== cur.key) {                              // another line / month: blank until it loads
        on = false; cur = { line_id: s.line_id, month: s.month, days: daysIn(s.month), key: key };
        pendingMarks = {}; paintCircles(null); renderRows([], true);
      }
      note(data.error || (data.loading ? "Loading…" : ""));
      return;
    }
    var switched = key !== cur.key || !on;
    on = true;
    cur = { line_id: s.line_id, month: s.month, days: sh.days || daysIn(s.month), key: key, current: sh.current || null,
            admin: !!sh.admin, today: /^\\d{4}-\\d{2}-\\d{2}$/.test(sh.today || "") ? sh.today : "",
            reopen: Array.isArray(sh.reopen) ? sh.reopen : [] };     // 2026-11-28: days of a rejected week
    if (switched) { pendingMarks = {}; filterDay = 0; }
    paintCircles(sh.marks);
    renderRows(sh.rows, switched);
    var n = pendingNow();
    if (!Object.keys(waiting).length)
      note(n ? n + " 4M change(s) pending: fill Product Details, Action Taken, Quality Result and Status"
             : (data.error || ""));
  };
})();
</script>
"""
# 2026-11-10 (operator): the Operator Visualization Sheet is FILLED BY THE USER
# and SAVED — no auto-fill from Shift Allocation any more (OPS_SCRIPT above is
# kept for reference, not installed).  Same limits as the 4M sheet: a day
# column only for the running shift's date (a still-pending day of an ended
# shift may be filled late while an operator-sheet rule is ON), the weekly
# manager sign only for this week, a text box filled in an earlier shift stays
# locked; a new row once the last row is used.  Data = cb-data {ops:true,
# sheet_no, sheetOps: GET /api/control-board/ops}; every change is posted as
# "cb-ops-save" {key, value} and saved by the Control Board ("cb-ops-ack").
OPS2_STYLE = """
<style>
/* MES Control Board: Operator sheet (saved) */
#operatorTable td.cb-lock { cursor: not-allowed; }
#operatorTable .cell-input[readonly] { cursor: default; }
#operatorTable .cell-input[readonly]:focus { background: transparent; }
#operatorTable td.cb-today.cb-screen { background: #fff7cc !important; }
#operatorTable td.cb-openday.cb-screen { background: #ffedd5 !important; }
#operatorTable .cb-dhide { display: none; }
#operatorTable td.status-cell[onclick^="cycleYN"] { font-size: 20px; line-height: 1; }
#operatorTable td.status-cell[onclick^="cycleYN"].cb-sq { font-size: 26px; font-weight: normal; -webkit-text-stroke: 0.6px currentColor; }
#operatorTable tr.cb-m4row td.status-cell { font-size: 13px; font-weight: bold; }
#operatorTable tr.cb-m4row td.status-cell.cb-dash { font-size: 18px; cursor: default; }
#operatorTable img.cb-sign { display: block; max-width: 100%; max-height: 26px; margin: 0 auto; object-fit: contain; }
#operatorTable input[data-cb-sign] { cursor: default; text-align: center; }
/* 2026-11-17: Change Information Note of an operator's day (screen only, never in the PDF) */
#operatorTable td.status-cell { position: relative; }
#operatorTable .cb-cinb { display: none; }
#operatorTable .cb-cinb.cb-screen { display: block; position: absolute; top: 1px; right: 1px; z-index: 2; min-width: 16px;
  height: 11px; padding: 0 2px; border-radius: 3px; background: #dc2626; color: #fff; cursor: pointer;
  font: 700 8px/11px Arial, sans-serif; letter-spacing: .02em; text-align: center; }
#operatorTable .cb-cinb.cb-cin-qa.cb-screen { background: #d97706; }
#operatorTable .cb-cinb.cb-cin-ok.cb-screen { background: #16a34a; }
/* 2026-12-09: the line an operator worked on that day (Shift Allocation), in place of a mark - printed too */
#operatorTable td .cb-oline { display: block; font-family: Arial, sans-serif; font-weight: 400; line-height: 1.05;
  color: #000; text-align: center; white-space: normal; overflow-wrap: normal; letter-spacing: 0;
  -webkit-text-stroke: 0; }   /* 2026-12-11: thinner (the day box's 0.6 px stroke is for the marks only) */
#operatorTable td .cb-oline > span { display: block; }
/* 2026-11-20: one-tap symbol picker (screen only, never in the PDF) */
.cb-pick-ov { position: fixed; top: 0; right: 0; bottom: 0; left: 0; z-index: 9999; background: rgba(15,23,42,.35);
  display: flex; align-items: center; justify-content: center; }
.cb-pick { background: #fff; border-radius: 12px; box-shadow: 0 12px 40px rgba(0,0,0,.35); padding: 10px 12px 12px;
  min-width: 300px; max-width: 92vw; font-family: Arial, sans-serif; }
.cb-pick-h { display: flex; align-items: center; justify-content: space-between; gap: 14px; padding: 2px 2px 8px;
  font: 700 15px Arial, sans-serif; color: #0f172a; }
.cb-pick-x { border: none; background: #f1f5f9; border-radius: 8px; width: 38px; height: 38px; font-size: 18px; color: #334155; cursor: pointer; }
.cb-pick-opt { display: flex; align-items: center; gap: 14px; width: 100%; min-height: 54px; margin: 5px 0; padding: 6px 14px;
  border: 1.5px solid #e2e8f0; border-radius: 10px; background: #fff; cursor: pointer; text-align: left;
  font: 15px Arial, sans-serif; color: #0f172a; }
.cb-pick-opt:hover, .cb-pick-opt:active { background: #f1f5f9; }
.cb-pick-opt.cb-on { border-color: #2563eb; background: #eff6ff; font-weight: 700; }
.cb-pick-ic { width: 40px; flex: 0 0 40px; display: flex; align-items: center; justify-content: center; font-size: 26px; font-weight: 700; line-height: 1; }
.cb-pick-ic .cb-msvgw { display: inline-flex; }
.cb-pick-ic svg { width: 34px; height: 32px; }
.cb-pick-clr { color: #b91c1c; }
@media print { .cb-pick-ov { display: none !important; } }
</style>
"""
OPS2_SCRIPT = """
<script>
/* MES Control Board: Operator Visualization Sheet - filled by the user, saved. */
(function () {
  var table = document.getElementById("operatorTable");
  if (!table) return;
  var MIN_ROWS = 14;
  // PROCESS gets the room it needs (115 -> 142 px) from S.NO. and EMP. CODE
  var cols = table.querySelectorAll("col");
  if (cols.length >= 5) { cols[0].style.width = "48px"; cols[1].style.width = "85px"; cols[3].style.width = "142px"; }
  [].forEach.call(table.querySelectorAll("td"), function (td) {
    var t = td.textContent.trim();
    if (t === "[ STATUS ]") {
      td.parentNode.classList.add("cb-legend");
      if (td.parentNode.nextElementSibling) td.parentNode.nextElementSibling.classList.add("cb-legend");
    }
    if (t === "( More than 3 days )") td.classList.add("cb-legend-note");
  });
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function note(t) { if (window.cbNote) window.cbNote(t); }
  function norm(t) { return String(t || "").replace(/\\s+/g, " ").trim().toUpperCase(); }
  function opRows() {
    return [].slice.call(table.rows).filter(function (r) { return r.querySelector('td.status-cell[onclick^="cycleStatus"]'); });
  }
  var first = opRows();
  if (!first.length) return;
  var tmpl = first[0].cloneNode(true);
  [].forEach.call(tmpl.cells, function (td) { td.classList.remove("bb-m"); });
  var extra = {};
  [].forEach.call(table.rows, function (tr) {
    var t = norm(tr.cells[0] && tr.cells[0].textContent);
    if (t.indexOf("DEPLOYED ALL OPERATOR") === 0) extra.skill = tr;
    else if (t.indexOf("4 M CHANGE CONTROL SHEET UPDATED") === 0) extra.m4 = tr;
    else if (t.indexOf("NAME / SIGNATURE OF SUPERVISOR") === 0) extra.sup = tr;
    else if (t.indexOf("NAME / SIGN OF MANAGER") === 0) extra.mgr = tr;
  });
  if (extra.m4) extra.m4.classList.add("cb-m4row");
  // 2026-11-10 (later): EMP. CODE / NAME / PROCESS come from Shift Allocation
  // (read-only), START DAY stays blank; the user fills the day marks only.
  var ops = [], pnames = {};
  function weekOf(d) { return d <= 6 ? 1 : d <= 12 ? 2 : d <= 18 ? 3 : d <= 24 ? 4 : 5; }

  var on = false, curKey = "", cur = { line_id: "", month: "", days: 31, current: null, open: [] };
  var cells = {}, pending = {}, sending = {}, waiting = {}, seq = 0, els = {};
  var supSign = {}, supLeaders = {};
  // 2026-11-17 (operator): ● / □ on a run's first day, or an operator from another
  // line / zone, needs a Change Information Note — a small CIN mark on that day's
  // box (red: Part A to fill, amber: Quality feedback pending, green: filled);
  // a click on it opens the note (the Control Board shows it in a popup)
  var cinMap = {};
  function cinBadge(k, el) {
    var old = el.querySelector(".cb-cinb");
    if (old) old.parentNode.removeChild(old);
    var c = on && cinMap[k];
    if (!c) return;
    var b = document.createElement("span");
    b.className = "cb-cinb cb-screen" + (c.status === "A_PENDING" ? "" : c.status === "QA_PENDING" ? " cb-cin-qa" : " cb-cin-ok");
    b.textContent = "CIN";
    b.setAttribute("data-cin", String(c.id));
    b.title = (c.no || "") + " \u00b7 " + (c.why || "") + " \u00b7 " + (c.text || "") + " \u2014 click to open the Change Information Note";
    el.appendChild(b);
  }
  table.addEventListener("click", function (e) {
    var b = e.target && e.target.closest && e.target.closest(".cb-cinb");
    if (!b) return;
    e.stopPropagation(); e.preventDefault();               // not a mark change
    try { window.parent.postMessage({ type: "cb-cin-open", id: +b.getAttribute("data-cin") }, "*"); } catch (x) {}
  }, true);

  // rows: the printed 14, more once the last one is used
  function setRows(n) {
    var rs = opRows(), want = Math.max(MIN_ROWS, n);
    while (rs.length < want) { var last = rs[rs.length - 1]; last.parentNode.insertBefore(tmpl.cloneNode(true), last); rs = opRows(); }
    while (rs.length > want) { var r = rs[rs.length - 2]; r.parentNode.removeChild(r); rs = opRows(); }
    rs.forEach(function (r, i) { r.cells[0].textContent = String(i + 1); });
    return rs;
  }
  // every cell of the sheet gets its key (data-k)
  function mapCells() {
    els = {};
    [].forEach.call(table.querySelectorAll("[data-k]"), function (el) { el.removeAttribute("data-k"); });
    [].forEach.call(table.querySelectorAll(".cb-today, .cb-openday, td.cb-lock"), function (el) {
      el.classList.remove("cb-today", "cb-openday", "cb-lock");      // set again below for this month / crew
    });
    var put = function (el, k) { if (el) { el.setAttribute("data-k", k); els[k] = el; } };
    setRows(ops.length).forEach(function (r, i) {
      var c = r.cells, o = ops[i];
      // 2026-11-13: PROCESS = the first day's process (with its number); another
      // process on a later day shows as that number inside the day's mark
      [o ? o.code : "", o ? o.name : "", o ? (o.pno ? o.pno + ". " : "") + o.process : "", ""].forEach(function (v, j) {
        var td = c[1 + j], el = td && td.querySelector("input, textarea");
        if (!el || !on) return;
        if (el.tagName === "TEXTAREA") {                  // back to one line, re-fitted below
          var inp = document.createElement("input");
          inp.type = "text"; inp.className = el.className.replace(/\\s*cb-wrap/, "");
          td.replaceChild(inp, el); el = inp;
        }
        el.value = v || ""; el.readOnly = true; el.tabIndex = -1;
        fitWrap(el, v || "");
      });
      for (var d = 1; d <= 31; d++) {
        if (o) put(c[4 + d], "o" + o.id + ".d" + d);
        else if (on && c[4 + d]) { c[4 + d].textContent = ""; c[4 + d].classList.add("cb-lock"); }
      }
    });
    ["skill", "m4", "sup"].forEach(function (p) {
      var tr = extra[p];
      if (!tr) return;
      put(tr.cells[1] && tr.cells[1].querySelector("input"), p + ".e");
      if (p === "sup") return;              // its day boxes: the leader's signature (paintSup)
      for (var d = 1; d <= 31; d++) put(tr.cells[1 + d], p + ".d" + d);
    });
    if (extra.mgr) {
      put(extra.mgr.cells[1] && extra.mgr.cells[1].querySelector("input"), "mgr.e");
      for (var w = 1; w <= 5; w++) put(extra.mgr.cells[1 + w] && extra.mgr.cells[1 + w].querySelector("input"), "mgr.w" + w);
    }
    Object.keys(els).forEach(function (k) {
      var el = els[k];
      if (el.tagName !== "INPUT" || el._cb) return;
      el._cb = true;
      el.addEventListener("input", function () { fitInput(el); if (on) save(k, el.value, false); });
      el.addEventListener("blur", function () { if (on && pending.hasOwnProperty(k)) flush(k); });
    });
  }
  var meas = document.createElement("canvas").getContext("2d");
  // long names / processes (read-only, from Shift Allocation): a smaller font on
  // one line, else two lines (<= 12 px, never below 9 px) - as on 10-Nov
  function fitWrap(input, text) {
    input.style.fontSize = ""; input.title = text;
    if (!text) return;
    var cs = getComputedStyle(input),
        w = input.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0) - 2,
        base = parseFloat(cs.fontSize) || 13, size = base;
    var tw = function (sz) { meas.font = cs.fontWeight + " " + sz + "px " + cs.fontFamily; return meas.measureText(text).width; };
    if (w <= 0) return;
    while (size > base - 3 && tw(size) > w) size -= 0.5;
    if (tw(size) <= w) { input.style.fontSize = size < base ? size + "px" : ""; return; }
    size = Math.min(base - 1, 12);
    while (size > 9 && tw(size) > 1.8 * w) size -= 0.5;
    var ta = document.createElement("textarea");
    ta.className = input.className + " cb-wrap"; ta.value = text; ta.title = text; ta.rows = 2;
    ta.readOnly = true; ta.tabIndex = -1;
    ta.style.cssText = "resize:none;overflow:hidden;white-space:normal;line-height:1.15;font-size:" + size +
      "px;padding:" + Math.max(1, Math.round((input.offsetHeight - 2.3 * size) / 2)) + "px 4px 0;height:" + input.offsetHeight + "px";
    input.parentNode.replaceChild(ta, input);
  }
  function fitInput(el) {
    el.style.fontSize = "";
    var cs = getComputedStyle(el), base = parseFloat(cs.fontSize) || 13, size = base,
        w = el.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0) - 2;
    if (w <= 0 || !el.value) { el.title = el.value || ""; return; }
    var tw = function (sz) { meas.font = cs.fontWeight + " " + sz + "px " + cs.fontFamily; return meas.measureText(el.value).width; };
    while (size > 9 && tw(size) > w) size -= 0.5;
    if (size < base) el.style.fontSize = size + "px";
    el.title = el.value;
  }
  function today() {
    var c = cur.current;
    return c && String(c.date).slice(0, 7) === cur.month ? +String(c.date).slice(8, 10) : 0;
  }
  // 2026-11-14: a day after the line's production day (admin too)
  function future(d) { return !!cur.today && cur.month + "-" + (d < 10 ? "0" : "") + d > cur.today; }
  function firstOfWeek(w) { for (var d = 1; d <= 31; d++) if (weekOf(d) === w) return d; return 1; }
  function editable(k) {
    if (dayLine(k)) return false;                   // 2026-12-09: worked on another line that day
    if (dayOff(k)) return false;                    // 2026-12-09: the day is on the other sheet
    var c = cur.current, t = today(), m = /\\.d(\\d+)$/.exec(k), w = /\\.w(\\d)$/.exec(k);
    if (cur.admin) return m ? +m[1] <= cur.days && !future(+m[1])     // admin: any day up to today (2026-11-14)
                            : w ? !future(firstOfWeek(+w[1])) : true;
    if (m) return +m[1] <= cur.days && (+m[1] === t || cur.open.indexOf(+m[1]) >= 0);
    if (w) return !!t && weekOf(t) === +w[1];
    if (!t) return false;
    var x = cells[k];
    return !x || !String(x.v || "").trim() || (x.d === c.date && x.s === c.shift);
  }
  function lockMsg(k) {
    var dl = dayLine(k);
    if (dl) return "Worked on " + dl.f + " this day (Shift Allocation): the mark is filled on that line's sheet";
    var dof = dayOff(k);
    if (dof) return offMsg(dof);
    var m = /\\.d(\\d+)$/.exec(k), w = /\\.w(\\d)$/.exec(k);
    if ((m && future(+m[1])) || (w && future(firstOfWeek(+w[1])))) return "Future dates cannot be filled";
    if (!cur.current) return "No shift is running now: the sheet can be filled during the shift only";
    if (/\\.d\\d+$/.test(k)) return "Only the running shift's date can be filled: " + cur.current.label;
    if (/\\.w\\d$/.test(k)) return "Only this week's box can be signed";
    return "Filled in an earlier shift: it cannot be changed";
  }
  // 2026-11-12 (operator): the skill-matrix row shows the legend's symbols -
  // tick, cross, square - instead of YES ("YES" / "X" saved before show as tick /
  // cross).  (later) The 4M row below it shows "-" when the skill row is a tick
  // (nothing to update) and takes YES / NO only when it is a cross or a square;
  // blank until the skill row is marked.  "X" saved there before = NO.
  var SKILL_SHOW = { "YES": "\\u2713", "X": "\\u2715" };
  var M4_SHOW = { "X": "NO", "\\u2715": "NO", "\\u2713": "YES" };
  var M4_NEXT = { "": "YES", "YES": "NO", "NO": "" };
  function dayOf(k) { var m = /\\.d(\\d+)$/.exec(k); return m ? +m[1] : 0; }
  function skillOf(d) { var el = els["skill.d" + d]; return el ? el.textContent.trim() : ""; }
  // an operator's day mark drawn as a large shape, thin outline (operator: the marks
  // were too small for the box, then: borders too bold; then: first-day ● a
  // little smaller, the numbers a little bigger), with the day's process number inside when it differs
  // from the PROCESS column - never in the vacation marks (operator)
  function markSvg(v, no) {
    var sh, tc = "#000", fs = 16, tx = 14, ty = 13, txt = no;      // one number only (operator)
    if (v === "\\u25cb") sh = '<circle cx="14" cy="13" r="11.8" fill="none" stroke="#000" stroke-width="1.5"/>';
    else if (v === "\\u25cf") { sh = '<circle cx="14" cy="13" r="10.3" fill="#000"/>'; tc = "#fff"; }
    else if (v === "\\u25a1") sh = '<rect x="2.8" y="1.8" width="22.4" height="22.4" fill="none" stroke="#000" stroke-width="1.5"/>';
    else if (v === "\\u25b3") { sh = '<polygon points="14,1.2 27.2,24.8 0.8,24.8" fill="none" stroke="#000" stroke-width="1.5" stroke-linejoin="round"/>'; txt = ""; }
    else if (v === "\\u25b2") { sh = '<polygon points="14,0.5 27.5,25 0.5,25" fill="#000"/>'; txt = ""; }
    else return "";
    // no style on the svg itself: the PDF renderer (html2canvas) draws an svg's own
    // layout styles inside its picture and clips it - the wrapper centres it
    return '<span class="cb-msvgw"><svg class="cb-msvg" width="28" height="26" viewBox="0 0 28 26">' + sh +
      (txt ? '<text x="' + tx + '" y="' + ty + '" text-anchor="middle" dy="0.36em" font-family="Arial,sans-serif" font-weight="600" font-size="' +
             fs + '" fill="' + tc + '">' + txt + "</text>" : "") + "</svg></span>";
  }
  function dayNo(k) {                       // "o<id>.d<day>" -> that day's other process number(s)
    var m = /^o(\\d+)\\.d(\\d+)$/.exec(k);
    if (!m) return "";
    for (var i = 0; i < ops.length; i++)
      if (String(ops[i].id) === m[1]) return (ops[i].day_pno || {})[m[2]] || "";
    return "";
  }
  // 2026-12-09 (operator): "jab koi operator kisi dusri line par shift hota hai toh
  // pahle wali line ki sheet me us line ka name aana chahiye ... only line name,
  // number nahi" - a day the operator worked on another line (Shift Allocation)
  // and not on this one shows that line's name ("YNC") in the day's box; the box
  // takes no mark on this sheet (it is filled on that line's sheet)
  // 2026-12-09 (operator): "female operator only day shift me work karti hai" - an
  // operator allocated with the other sheet's crew is listed on both sheets; a day
  // that belongs to the other sheet stays blank and locked here (MES day_off)
  function dayOff(k) {                      // "o<id>.d<day>" -> {s: 2, name: "..."} or null
    var m = on && /^o(\\d+)\\.d(\\d+)$/.exec(k);
    if (!m) return null;
    for (var i = 0; i < ops.length; i++)
      if (String(ops[i].id) === m[1]) {
        var x = (ops[i].day_off || {})[m[2]];
        return x ? { s: x, name: ops[i].name || "" } : null;
      }
    return null;
  }
  function offMsg(x) { return "This day is on Sheet " + x.s + ": " + x.name + " worked with that sheet's crew (Shift Allocation)"; }
  function dayLine(k) {                     // "o<id>.d<day>" -> {n: ["YNC"], f: "YNC_SS (A shift: ...)"} or null
    var m = on && /^o(\\d+)\\.d(\\d+)$/.exec(k);
    if (!m) return null;
    for (var i = 0; i < ops.length; i++)
      if (String(ops[i].id) === m[1]) {
        var x = (ops[i].day_line || {})[m[2]];
        return x && x.n && x.n.length ? x : null;
      }
    return null;
  }
  function lineBox(el, x) {
    // 2026-12-11 (operator): the name on the first day of a stint only (MES day_line .s); the next days of the
    // stint stay blank, still locked with the tooltip.  A payload without .s draws every day as before.
    var names = (x.s ? x.s : x.n).slice(0, 2), longest = 0;
    names.forEach(function (n) { longest = Math.max(longest, String(n).length); });
    // a 38 px box: "YNC" large, "YMC RC" / "4W YNC" smaller, two lines (two lines that day) smaller still
    var fs = longest <= 3 ? 12 : longest <= 4 ? 11 : longest <= 6 ? 9 : 8;
    if (names.length > 1) fs = Math.min(fs, 9.5);
    var w = document.createElement("span");
    w.className = "cb-oline";
    w.style.fontSize = fs + "px";
    names.forEach(function (n) { var p = document.createElement("span"); p.textContent = n; w.appendChild(p); });
    el.innerHTML = "";
    if (names.length) el.appendChild(w);
    el.style.color = "";
    el.title = "Worked on " + x.f + " this day (Shift Allocation)";
  }
  function showVal(k, el, v) {
    if (el.tagName === "INPUT") { if (el.value !== v) { el.value = v; } fitInput(el); return; }
    if (/^o\\d+\\.d\\d+$/.test(k)) {            // an operator's day: the mark, drawn large
      var dof = dayOff(k);
      if (dof) { el.innerHTML = ""; el.style.color = ""; el.title = offMsg(dof); return; }   // 2026-12-09: on the other sheet
      var dl = dayLine(k);
      if (dl) { lineBox(el, dl); cinBadge(k, el); return; }    // 2026-12-09: on another line that day
      var no = v ? dayNo(k) : "", svg = v ? markSvg(v, no) : "";
      if (svg) {
        el.innerHTML = svg; el.style.color = "";
        el.title = no && !/[\\u25b3\\u25b2]/.test(v)
          ? "Process " + no.split(",").map(function (n) { return n + (pnames[n] ? " (" + pnames[n] + ")" : ""); }).join(" + ") + " this day"
          : "";
        cinBadge(k, el);
        return;
      }
      el.title = "";
      el.textContent = v || ""; el.style.color = "";     // (an old value with no drawing: as text)
      cinBadge(k, el);
      return;
    }
    var sv = v, col = "";
    if (/^skill\\.d/.test(k)) {
      sv = SKILL_SHOW[v] || v;
      col = sv === "\\u2715" ? "#d00" : sv === "\\u2713" ? "#080" : "";
    } else if (/^m4\\.d/.test(k) && on) {
      var sk = skillOf(dayOf(k));
      sv = sk === "\\u2713" ? "-" : !sk ? "" : (M4_SHOW[v] || v);
      col = sv === "NO" ? "#d00" : sv === "YES" ? "#080" : sv === "-" ? "#475569" : "";
    }
    el.textContent = sv;
    el.style.color = col;
    el.classList.toggle("cb-sq", sv === "\\u25a1" && /^skill\\./.test(k));
    el.classList.toggle("cb-dash", sv === "-");
  }
  function paintM4() {
    for (var d = 1; d <= 31; d++) {
      var k = "m4.d" + d, el = els[k];
      if (el && !pending.hasOwnProperty(k)) showVal(k, el, (cells[k] && cells[k].v) || "");
    }
  }
  // Name / Signature of Supervisor (Daily) = the line leader's signature (Shift
  // Allocation + Employee Master, sent by MES as sup_sign / leaders), shown ONLY
  // for a day whose two rows above both have a mark - never without values
  function paintSup() {
    var tr = extra.sup;
    if (!tr) return;
    var standalone = !on && !curKey;
    for (var d = 1; d <= 31; d++) {
      var td = tr.cells[1 + d], box = td && td.querySelector("input");
      if (!box) continue;
      var old = td.querySelector("img.cb-sign");
      if (old) td.removeChild(old);
      box.style.display = "";
      if (standalone) continue;                   // opened on its own: as drawn
      box.setAttribute("data-cb-sign", "1"); box.readOnly = true; box.tabIndex = -1; box.value = "";
      var a = els["skill.d" + d], b = els["m4.d" + d];
      var marked = !!(on && a && b && a.textContent.trim() && b.textContent.trim());
      var sg = marked ? supSign[String(d)] : null, L = sg && sg.leader ? supLeaders[String(sg.leader)] : null;
      // the leader saved in Shift Allocation with THIS crew that day - never the
      // leader of the shift running now (operator, 12-Nov)
      box.title = !marked ? "The line leader's signature appears once the rows above are filled for the day"
                : !sg ? "Loading the line leader\\u2026"
                : !sg.shift ? "Shift Allocation is not saved for this crew on this day: no signature"
                : !L ? "No line leader saved in Shift Allocation for this crew's " + sg.shift + " shift"
                : (L.name || "");
      if (L && L.signature) {
        var img = document.createElement("img");
        img.className = "cb-sign"; img.src = L.signature; img.alt = L.name || "";
        img.title = (L.name || "") + (sg.shift ? " (" + sg.shift + " shift)" : "");
        box.style.display = "none"; td.insertBefore(img, box);
      } else if (L && L.name) { box.value = L.name; fitInput(box); }
    }
  }
  // 2026-11-10 (operator): the day columns follow the month — a 28/30-day month
  // spreads its days over the width instead of leaving the last columns blank
  var dayCols = [].slice.call(table.querySelectorAll("col"), 5, 36);
  var headRow = [].filter.call(table.rows, function (r) { return norm(r.cells[0] && r.cells[0].textContent) === "S.NO."; })[0];
  function applyDays(n) {
    if (!(n >= 28 && n <= 31)) n = 31;
    var w = (31 * 38) / n;
    dayCols.forEach(function (c, i) { c.style.width = (i < n ? w.toFixed(3) : "0") + "px"; });
    var hide = function (td, d) { if (td) td.classList.toggle("cb-dhide", d > n); };
    for (var d = 1; d <= 31; d++) {
      if (headRow) hide(headRow.cells[4 + d], d);
      opRows().forEach(function (r) { hide(r.cells[4 + d], d); });
      ["skill", "m4", "sup"].forEach(function (p) { if (extra[p]) hide(extra[p].cells[1 + d], d); });
    }
  }
  function render() {
    mapCells();
    if (on) applyDays(cur.days);
    var t = today(), focus = document.activeElement;
    Object.keys(els).forEach(function (k) {
      var el = els[k], ed = on && editable(k);
      if (!(el === focus || pending.hasOwnProperty(k))) showVal(k, el, (cells[k] && cells[k].v) || "");
      if (el.tagName === "INPUT") { el.readOnly = on && !ed; el.tabIndex = on && !ed ? -1 : 0; }
      else el.classList.toggle("cb-lock", on && !ed);
      var m = /\\.d(\\d+)$/.exec(k), td = el.tagName === "INPUT" ? el.closest("td") : el;
      if (m && td) {
        td.classList.toggle("cb-today", on && +m[1] === t);
        td.classList.toggle("cb-openday", on && +m[1] !== t && cur.open.indexOf(+m[1]) >= 0);
        td.classList.add("cb-screen");
      }
    });
    paintM4();
    paintSup();
  }
  // saving: one request per cell at a time; the newest value goes after the ack
  function save(k, v, now) {
    pending[k] = v;
    clearTimeout(save["t" + k]);
    if (now) flush(k); else save["t" + k] = setTimeout(function () { flush(k); }, 700);
  }
  function flush(k) {
    clearTimeout(save["t" + k]);
    if (!pending.hasOwnProperty(k) || sending[k]) return;
    var v = pending[k];
    sending[k] = true;
    var s = ++seq;
    waiting[s] = { k: k, v: v };
    try { window.parent.postMessage({ type: "cb-ops-save", seq: s, line_id: cur.line_id, month: cur.month, key: k, value: v }, "*"); } catch (x) {}
    note("Saving\\u2026");
  }
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-ops-ack") return;
    var w = waiting[e.data.seq];
    delete waiting[e.data.seq];
    if (!w) return;
    sending[w.k] = false;
    if (!e.data.ok) {
      delete pending[w.k];
      if (els[w.k]) showVal(w.k, els[w.k], (cells[w.k] && cells[w.k].v) || "");
      paintM4();
      paintSup();
      note("Not saved: " + (e.data.error || "error"));
      return;
    }
    var c = cur.current || {};
    cells[w.k] = { v: w.v, d: c.date || null, s: c.shift || null };
    if (pending[w.k] !== w.v) flush(w.k); else delete pending[w.k];
    if (!Object.keys(waiting).length) { var t = new Date(); note("Saved " + two(t.getHours()) + ":" + two(t.getMinutes())); }
  });
  var origStatus = window.cycleStatus, origYN = window.cycleYN;
  // 2026-11-20 (operator): "desired symbol ke liye bar bar tap karna padta hai -
  // single tap pe ek popup aaye, usme se symbol select kar loon".  One tap opens
  // a picker with every mark of that row; the pick is saved exactly like the
  // old click cycle did (same locks, same save, same 4M / supervisor repaint).
  var PICK = {
    o: [["\\u25cf", "First day"], ["\\u25a1", "Training done"], ["\\u25cb", "After training done (2 days)"],
        ["\\u25b3", "Vacation"], ["\\u25b2", "Vacation without information"]],
    skill: [["\\u2713", "Yes \\u2014 deployed as per skill matrix"], ["\\u2715", "No"], ["\\u25a1", "Multi skill"]],
    m4: [["YES", "Yes"], ["NO", "No"]]
  };
  var pickBox = null;
  function closePick() { if (pickBox) { pickBox.parentNode && pickBox.parentNode.removeChild(pickBox); pickBox = null; } }
  function pickTitle(k) {
    var d = dayOf(k), m = /^o(\\d+)\\.d/.exec(k), who = "";
    if (m) { for (var i = 0; i < ops.length; i++) if (String(ops[i].id) === m[1]) { who = ops[i].name || ops[i].code || ""; break; } }
    return (m ? (who || "Operator") : /^skill/.test(k) ? "Skill matrix" : "4M change") + " \\u00b7 day " + d;
  }
  function openPick(td, k, opts, curV, apply) {
    closePick();
    var ov = document.createElement("div");
    ov.className = "cb-pick-ov";
    var z = parseFloat(document.documentElement.style.zoom) || 1;      // the sheet zooms itself to fit: undo it here
    if (z !== 1) ov.style.zoom = String(1 / z);
    var box = document.createElement("div");
    box.className = "cb-pick";
    var h = document.createElement("div");
    h.className = "cb-pick-h";
    h.textContent = pickTitle(k);
    var x = document.createElement("button");
    x.type = "button"; x.className = "cb-pick-x"; x.textContent = "\\u2715"; x.title = "Close";
    x.addEventListener("click", function (e) { e.stopPropagation(); closePick(); });
    h.appendChild(x);
    box.appendChild(h);
    var isOp = /^o\\d+\\.d/.test(k);
    opts.forEach(function (o) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "cb-pick-opt" + (o[0] === curV ? " cb-on" : "");
      var ic = isOp ? markSvg(o[0], "") : "";
      var col = o[0] === "\\u2715" || o[0] === "NO" ? "#d00" : o[0] === "\\u2713" || o[0] === "YES" ? "#080" : "#000";
      b.innerHTML = '<span class="cb-pick-ic"' + (ic ? "" : ' style="color:' + col + '"') + ">" + (ic || o[0]) + "</span>" +
                    '<span class="cb-pick-l"></span>';
      b.lastChild.textContent = o[1];
      b.addEventListener("click", function (e) { e.stopPropagation(); closePick(); apply(o[0]); });
      box.appendChild(b);
    });
    if (curV) {
      var c = document.createElement("button");
      c.type = "button"; c.className = "cb-pick-opt cb-pick-clr";
      c.innerHTML = '<span class="cb-pick-ic">\\u232b</span><span class="cb-pick-l">Clear this box</span>';
      c.addEventListener("click", function (e) { e.stopPropagation(); closePick(); apply(""); });
      box.appendChild(c);
    }
    ov.appendChild(box);
    ov.addEventListener("click", function (e) { if (e.target === ov) closePick(); });   // tap outside = cancel
    document.body.appendChild(ov);
    pickBox = ov;
    // the frame is as tall as the sheet and the page scrolls around it: open the
    // picker beside the tapped box (kept inside the frame), not mid-sheet
    try {
      var r = td.getBoundingClientRect(), dr = document.documentElement.getBoundingClientRect();
      var frac = dr.height > 0 ? (r.top + r.height / 2 - dr.top) / dr.height : 0.5;
      var H = ov.clientHeight, bh = box.offsetHeight;
      if (H > bh + 16 && frac >= 0 && frac <= 1) {
        ov.style.alignItems = "flex-start";
        box.style.marginTop = Math.round(Math.min(H - bh - 8, Math.max(8, frac * H - bh / 2))) + "px";
      }
    } catch (x) {}
  }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closePick(); });
  function cycle(td, orig) {
    if (!on && curKey) return;                        // MES sheet still loading
    if (!on) return orig(td);                         // opened on its own: as drawn
    var k = td.getAttribute("data-k");
    if (!k) return;
    if (!cur.line_id) { note("Select a line first"); return; }
    if (!editable(k)) { note(lockMsg(k)); return; }
    var stored = pending.hasOwnProperty(k) ? pending[k] : ((cells[k] && cells[k].v) || "");
    var opts, curV = stored;
    if (/^m4\\.d/.test(k)) {                       // the 4M row: "-" / YES / NO by the skill row
      var d = dayOf(k), sk = skillOf(d);
      if (pending.hasOwnProperty("skill.d" + d)) { note("Saving the skill-matrix mark\\u2026"); return; }
      if (!sk) { note("Mark the skill-matrix row first: YES / NO is filled when it is \\u2715 or \\u25a1"); return; }
      if (sk === "\\u2713") { note("Not needed: all operators are deployed as per the skill matrix (\\u2713)"); return; }
      opts = PICK.m4; curV = M4_SHOW[stored] || stored;
    } else if (/^skill\\.d/.test(k)) {
      opts = PICK.skill; curV = SKILL_SHOW[stored] || stored;
    } else if (/^o\\d+\\.d/.test(k)) {
      opts = PICK.o;
    } else {                                          // any other mark box: the old one-step cycle
      td.textContent = stored;
      orig(td);
      return put(td.textContent.trim());
    }
    function put(nv) {
      if (!editable(k)) { note(lockMsg(k)); return; }  // the shift may have ended while the picker was open
      showVal(k, td, nv);
      save(k, nv, true);
      if (/^skill\\.d/.test(k)) paintM4();
      paintSup();
    }
    openPick(td, k, opts, curV, put);
  }
  window.cycleStatus = function (td) { cycle(td, origStatus); };
  window.cycleYN = function (td) { cycle(td, origYN); };
  // a click on a read-only box says why
  table.addEventListener("click", function (e) {
    var el = e.target && e.target.closest && e.target.closest("input[data-k]");
    if (el && on && el.readOnly) note(lockMsg(el.getAttribute("data-k")));
    var st = e.target && e.target.closest && e.target.closest("td");
    if (on && st && st.parentNode === extra.sup && st.cellIndex > 1) {
      var im = st.querySelector("img.cb-sign"), bx = st.querySelector("input");
      note(im ? "Signed: " + (im.title || im.alt) : (bx && bx.title) || "");
    }
  });
  function statusNote() {
    if (!ops.length) return "No crew saved in Shift Allocation for this sheet this month";
    var nc = Object.keys(cinMap).filter(function (k) { return cinMap[k].pending && els[k] && !dayOff(k); }).length;
    if (nc) return nc + " Change Information Note(s) to fill: click the red CIN mark";
    return cur.current ? "Fill for " + cur.current.label + (cur.open.length ? " \\u00b7 pending day(s) " + cur.open.join(", ") + " may still be filled" : "")
                       : "No shift is running now: the sheet is read-only";
  }
  window.cbOnData = function (d, s) {
    if (!d || !d.ops) return;
    window.cbTitleExtra = d.sheet_no ? "Sheet " + d.sheet_no : "";
    var key = (s.line_id || "") + "|" + (s.month || "");
    var sh = d.sheetOps;
    if (!s.line_id) {
      on = true; curKey = key; cells = {}; pending = {}; ops = []; supSign = {}; supLeaders = {}; cinMap = {};
      cur = { line_id: "", month: s.month, days: 31, current: null, open: [] };
      render(); note("Select a line");
      return;
    }
    if (!sh || String(sh.line_id) !== String(s.line_id) || sh.month !== s.month) {
      if (key !== curKey) {
        on = false; curKey = key; cells = {}; pending = {}; ops = []; supSign = {}; supLeaders = {}; cinMap = {};
        cur = { line_id: s.line_id, month: s.month, days: 31, current: null, open: [] };
        render();
      }
      note(d.error || (d.loading ? "Loading\\u2026" : ""));
      return;
    }
    if (key !== curKey || !on) pending = {};
    on = true; curKey = key;
    cur = { line_id: s.line_id, month: s.month, days: sh.days || 31, current: sh.current || null, open: sh.open_days || [],
            admin: !!sh.admin, today: /^\\d{4}-\\d{2}-\\d{2}$/.test(sh.today || "") ? sh.today : "",
            reopen: Array.isArray(sh.reopen) ? sh.reopen : [] };     // 2026-11-28: days of a rejected week
    cells = sh.cells || {};
    ops = sh.operators || [];
    pnames = sh.process_nos || {};
    supSign = sh.sup_sign || {}; supLeaders = sh.leaders || {};
    cinMap = sh.cin || {};
    render();
    if (!Object.keys(waiting).length) note(statusNote());
  };
})();
</script>
"""
# 2026-11-10 (operator: "value input me bahut chhoti hai, visibility kam hai
# aur legend bhi — size bada kar de aur colour bhi dark kar de"; then "values
# ko bold mat kar, only colour black, thoda sa size bada").  Entries
# 11 -> 13 px black (not bold), day marks 14 -> 22 px with a heavier stroke (the thin
# ○ read as grey), legend rows 11 -> 15 px black, bottom row labels 11 -> 13 px.
# The two legend rows get class cb-legend from OPS_SCRIPT (found by "[ STATUS ]").
OPS_STYLE = """
<style>
/* MES Control Board: bigger, darker entries and legend. */
#operatorTable .cell-input { font-size: 13px; color: #000; }
#operatorTable .cell-input::placeholder { font-size: 12px; font-weight: normal; }
#operatorTable td .cb-msvgw { display: inline-block; width: 28px; height: 26px; line-height: 0; vertical-align: middle; }
#operatorTable td svg.cb-msvg { pointer-events: none; }
#operatorTable td.status-cell[onclick^="cycleStatus"] { font-size: 22px; line-height: 1;
  -webkit-text-stroke: 0.6px currentColor; }
#operatorTable tr.cb-legend { height: 30px !important; }
#operatorTable tr.cb-legend td { font-size: 15px !important; color: #000 !important; }
#operatorTable tr.cb-legend td.cb-legend-note { font-size: 13px !important; }
#operatorTable td.text-left[colspan="4"] { font-size: 13px !important; color: #000; }
#operatorTable td.text-left[colspan="4"] span { font-size: 12px !important; font-weight: bold !important; }
#operatorTable .cb-sym { font-size: 18px; line-height: 1; vertical-align: -1px; }
#operatorTable .cb-sym.big { font-size: 24px; vertical-align: -3px; -webkit-text-stroke: 0.6px currentColor; }
</style>
"""
# Fixed text of a format, exact match (each must be found once).  2026-11-06
# (operator, Operator Status): the legend of the two YES / NO rows was missing
# its symbols — "YES ✓ / NO X / FOR MULTI SKILL □" and "( IF X OR □ )".
SHEET_FIXES = {
    # 2026-11-12: Q Chart — the template's placeholders become the company's
    # (logo + name, as on every other sheet), a plain toolbar title, and the
    # chart page is the PDF's crop (`sheet`, see cb-pdf-render.js target()).
    "q-chart.html": [
        # 2026-11-13 (operator): no bulk clear — earlier days are locked
        ('<button onclick="location.reload()">Clear Data</button>', ""),
        ("<title>Portrait Q Chart - Perfect No Overlap</title>", "<title>Q Chart</title>"),
        ("<strong>PORTRAIT Q CHART (ZERO OVERLAP - 100% PERFECT)</strong>", "<strong>Q CHART</strong>"),
        ('<div class="logo-box">YOUR<br>COMPANY</div>', LOGO_HTML),
        ("YOUR COMPANY DEVICE INDIA PVT. LTD.", "TOYOTA BOSHOKU DEVICE INDIA PVT. LTD."),
        ('<div class="page-container">', '<div class="page-container sheet">'),
        # 2026-11-12: FEBRUARY's 29th follows this box (q-chart-layout.js qSyncFeb)
        ('<input class="inp" placeholder="e.g. 2026">', '<input class="inp" id="q-year" placeholder="e.g. 2026-27">'),
    ],
    # 2026-11-14: Change Information Note — the template's placeholders become
    # the company's logo and name, as on every other sheet
    "change-info-note.html": [
        ('<div style="border:2px solid #b30000; padding:8px; display:inline-block;">YOUR<br>COMPANY</div>', LOGO_HTML),
        ("YOUR COMPANY DEVICE INDIA PVT. LTD.", "TOYOTA BOSHOKU DEVICE INDIA PVT. LTD."),
        # 2026-11-17: the note is saved now — "Clear Form" (a reload) is gone
        ('<button onclick="location.reload()">Clear Form</button>', ""),
    ],
    # 2026-11-12: 5S Daily Check Sheet — hint in English; the 1600 px table sat
    # in a 1600 px box with 15 px padding, so it scrolled inside itself
    "5s-daily-check-sheet.html": [
        ('<button onclick="window.location.reload()">Clear All</button>', ""),
        ("(Boxes par click karein: Blank &rarr; ✓ &rarr; ✕)", "(Click a box: Blank &rarr; ✓ &rarr; ✕)"),
        ("max-width: 1600px;\n            margin: 0 auto 10px auto;", "max-width: 1630px;\n            margin: 0 auto 10px auto;"),
        ("max-width: 1600px;\n            margin: 0 auto;\n", "max-width: 1630px;\n            margin: 0 auto;\n"),
        # 2026-12-07 (operator): "sub zone ki jagah line kar de … sub zone leader me line leader"
        ('( Sub Zone : <input class="header-input"> ) }', '( Line : <input class="header-input"> ) }'),
        ('Sub Zone Leader : <input class="header-input" style="width:150px;">',
         'Line Leader : <input class="header-input" style="width:260px;">'),
    ],
    # 2026-11-12: the Clear confirmation in English
    "defect-recording-sheet.html": [
        ('confirm("Kya aap saara data clear karna chahte hain?")', 'confirm("Clear all entries on this sheet?")'),
        ('<button onclick="clearSheet()">Clear All</button>', ""),
    ],
    "defect-recording-sheet-recliner.html": [
        ('confirm("Kya aap saara data clear karna chahte hain?")', 'confirm("Clear all entries on this sheet?")'),
        ('<button onclick="clearSheet()">Clear All</button>', ""),
    ],
    # 2026-11-13 (operator): no bulk clear / mark-all — earlier days are locked
    "track-record-sheet.html": [
        ('<button onclick="clearSheet()">Clear All Data</button>', ""),
    ],
    "annual-safety-chart.html": [
        ('<button onclick="markAllSafe()">Mark All Safe (Green)</button>', ""),
        ('<button onclick="resetSafetyChart()">Reset All</button>', ""),
        # 2026-11-14 (operator): LINE under YEAR (a line dropdown, as on the other sheets)
        ("'<td colspan=\"5\" rowspan=\"2\" class=\"bt-m bb-m bl-m br-m\" style=\"font-family:Arial,sans-serif; font-size:15px; font-weight:bold; padding-left:6px;\">' +",
         "'<td colspan=\"5\" class=\"bt-m bb-t bl-m br-m\" style=\"font-family:Arial,sans-serif; font-size:15px; font-weight:bold; padding-left:6px;\">' +"),
        ("'<td colspan=\"28\" class=\"bt-m bb-m bl-m br-m\" style=\"font-family:Arial,sans-serif; font-size:18px; text-align:center;\">ANNUAL SAFETY CHART</td>' +",
         "'<td colspan=\"28\" class=\"bt-m bb-m bl-m br-m\" style=\"font-family:Arial,sans-serif; font-size:18px; text-align:center;\">ANNUAL SAFETY CHART</td>' +"
         "\n                '<td colspan=\"5\" class=\"bt-t bb-m bl-m br-m\" style=\"font-family:Arial,sans-serif; font-size:15px; font-weight:bold; padding-left:6px;\">' +"
         "\n                '<div style=\"display:flex; align-items:center; width:100%; height:100%;\"><span>LINE:-</span><input type=\"text\" class=\"inline-input\" style=\"font-size:14px; font-weight:bold; width:120px;\"></div>' +"
         "\n                '</td>' +"),
    ],
    # 2026-11-10: the 4M sheet is saved now — "Reset All" would wipe the month
    "4m-change-control-sheet.html": [
        ('<button onclick="clearSheet()">Reset All</button>', ""),
    ],
    "operator-status.html": [
        # 2026-11-10: saved now — "Clear All" would wipe the month
        ('<button onclick="resetSheet()">Clear All</button>', ""),
        # 2026-11-10: the legend's ▲ (vacation without information) in the click cycle
        # 2026-11-13 (operator): P (Unplanned Leave) removed - it is never filled
        ("const symbols = ['', '●', '□', '○', '△', 'P'];", "const symbols = ['', '●', '□', '○', '△', '▲'];"),
        ("△ (Vacation) &rarr; P (Unplanned Leave)", "△ (Vacation) &rarr; ▲ (Vacation Without Information)"),
        ("(YES &nbsp;&nbsp;&nbsp;&nbsp; /", "(YES \u2713 /"),
        ("FOR MULTI SKILL)", "FOR MULTI SKILL \u25a1)"),
        ("( IF X OR &nbsp;&nbsp;&nbsp;&nbsp; )", "( IF \u2715 OR \u25a1 )"),
        # 2026-11-12 (operator): tick / cross / square instead of YES / X
        ("NO X &nbsp;&nbsp; /", "NO \u2715 &nbsp;&nbsp; /"),
        ("const symbols = ['', 'YES', 'X'];", "const symbols = ['', '\u2713', '\u2715', '\u25a1'];"),
        ("(symbols[nextIdx] === 'X') ? '#d00' : ((symbols[nextIdx] === 'YES') ? '#080' : '#000')",
         "(symbols[nextIdx] === '\u2715') ? '#d00' : ((symbols[nextIdx] === '\u2713') ? '#080' : '#000')"),
        # 2026-11-10: legend symbols in their own span (OPS_STYLE sizes them;
        # \u25a1 and \u25cb are drawn far smaller than \u25cf \u25b3 \u25b2 by the font)
        ("\u25cf\uff1aFIRST DAY", '<span class="cb-sym">\u25cf</span>\uff1aFIRST DAY'),
        ("\u25a1\uff1aTRAINING DONE", '<span class="cb-sym big">\u25a1</span>\uff1aTRAINING DONE'),
        ("\u25cb\uff1aAFTER TRAINING DONE (2 DAYS)", '<span class="cb-sym big">\u25cb</span>\uff1aAFTER TRAINING DONE (2 DAYS)'),
        ("\u25b3\uff1aVACATION\n", '<span class="cb-sym">\u25b3</span>\uff1aVACATION\n'),
        ("\u25b2 \uff1aVACATION WITHOUT INFORMATION", '<span class="cb-sym">\u25b2</span> \uff1aVACATION WITHOUT INFORMATION'),
    ],
}
# 2026-11-11 — Defect Recording Sheet filled from the Red Bin portal (operator:
# "defect recording sheet me feed karwa rejection ko ... uss par click karne
# par uska summary page aayega").  The Control Board posts the line's month
# (/api/line-rejection/sheet) in as data.rej; this lays it out on the format:
#   one block per SHIFT:- header (the shift box says which shift: A / B, or C
#   if typed), in-process defect rows (1-7) and FINAL INSPECTION rows (1-4),
#   each defect on its PROCESS / CHILD PART row by its cause, handling damage
#   on the ABNORMAL HANDLING row, TOTAL REJECTION QTY per day, LAST MONTH
#   REJECTION per defect.  More defects than rows -> the last row is "Other
#   defects (n)".  Filled cells are read-only and open the summary of their
#   rejections in the MES page ("cb-rj-open" with the record ids).  Rows the
#   Red Bin does not feed (Recliner "Welding spatter repair") stay manual.
DEFECT_SCRIPT = """
<style>
#mainDefectSheet input.cb-rj { color: #b91c1c; font-weight: 700; }
#mainDefectSheet input.cb-rj-name { color: #0f172a; font-weight: 700; }
#mainDefectSheet input.cb-rj-link { cursor: pointer; }
#mainDefectSheet input.cb-rj-link:hover { background: #fee2e2; outline: 1px solid #fca5a5; }
#mainDefectSheet input.cb-f { font-weight: 700; }
@media print { #mainDefectSheet input.cb-rj-link:hover { background: transparent; outline: none; } }
/* 2026-12-21 (operator): rows as high as the sheet needs to fill A3 landscape (heights set by
   fitRows below), extra defect rows instead of "Other defects", PDF / print on A3 landscape */
#mainDefectSheet td { line-height: 1.1; }
#mainDefectSheet .cell-input { min-height: 0; padding: 0 2px; }
#mainDefectSheet img[alt="Toyota Boshoku"] { height: 26px !important; }
#mainDefectSheet tr.cb-xrow input { cursor: default; }
@page { size: A3 landscape; margin: 5mm; }
</style>
<style id="cb-print-fit"></style>
<script>
/* MES Control Board: Defect Recording Sheet filled from the Red Bin rejections. */
(function () {
  var T = document.getElementById("mainDefectSheet");
  if (!T) return;
  var MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  function txt(el) { return String(el.textContent || "").replace(/\\s+/g, " ").trim().toUpperCase(); }
  function inp(td) { return td ? td.querySelector("input") : null; }
  // the last 32 cells of a row = 31 days + TOTAL
  function grid(tr) {
    var tds = tr.children, n = tds.length;
    if (n < 32) return null;
    var days = [];
    for (var i = n - 32; i < n - 1; i++) days.push(tds[i]);
    return { days: days, total: tds[n - 1] };
  }
  // ---- read the format: a block per "SHIFT:-" header
  var blocks = [], cur = null, section = "proc", slot = null, TPL = null;
  [].forEach.call(T.rows, function (tr) {
    var tds = [].slice.call(tr.children), lab = tds.map(txt), t = txt(tr);
    tr.setAttribute("data-h0", String(parseFloat(tr.style.height) || tr.offsetHeight || 32));
    if (/SIGNATURE BY/.test(t)) tr.setAttribute("data-keep", "1");
    var si = -1;
    lab.forEach(function (x, i) { if (si < 0 && /^SHIFT ?:-?$/.test(x)) si = i; });
    if (si >= 0) {
      cur = { shift: inp(tds[si + 1]), proc: [], fi: [], abnormal: null, total: null,
              rows: [], sign: null, done: false };
      blocks.push(cur); section = "proc"; slot = null;
      return;
    }
    if (!cur) return;
    // 2026-11-12: TOTAL REJECTION QTY = a formula over every quantity row of the
    // block (Red Bin, typed, Recliner welding spatter); the leader-sign row
    if (/^TOTAL REJECTION QTY/.test(t)) { cur.total = grid(tr); cur.done = true; return; }
    if (/SIGNATURE BY LINE LEADER/.test(t)) { cur.sign = grid(tr); return; }
    if (!cur.done) {
      var gr = grid(tr);
      if (gr && inp(gr.days[0]) && inp(gr.total)) cur.rows.push(gr);
    }
    if (t === "FINAL INSPECTION DEFECT") { section = "fi"; slot = null; return; }
    var pi = lab.indexOf("PROCESS"), ci = lab.indexOf("CHILD PART");
    var name = tr.querySelector('input[placeholder="Defect Name"]');
    if (pi >= 0 && name) {
      slot = { name: name, last: inp(tds[pi - 1]), process: grid(tr), child: null, trs: [tr] };
      cur[section].push(slot);
      if (!TPL) TPL = [tr.cloneNode(true)];
      return;
    }
    if (ci >= 0 && slot && !slot.child) {
      slot.child = grid(tr); slot.trs.push(tr);
      if (TPL && TPL.length === 1) TPL.push(tr.cloneNode(true));
      return;
    }
    if (/ABNORMAL HANDLING/.test(t)) { cur.abnormal = grid(tr); return; }
  });
  if (!blocks.length) return;
  document.documentElement.setAttribute("data-cb-page", "a3-landscape");      // cb-pdf-render.js: A3 landscape page
  blocks.forEach(function (b) {
    b.n0 = { proc: b.proc.length, fi: b.fi.length, rows: b.rows.length }; b.extra = [];
    // the format numbers the B block's Final Inspection rows 2-5: every section counts from 1
    ["proc", "fi"].forEach(function (sec) { b[sec].forEach(function (sl, i) { sl.trs[0].firstElementChild.textContent = String(i + 1); }); });
  });

  // ---- 2026-12-21 (operator: "kuchh defect ko others me show kar rha hai agar row kam pad rahi
  // hai toh row ki height kam kar de auto me, kafi khali space hai row me"): more defects than
  // rows -> extra defect rows (MES-filled, read-only, never auto-saved: .cb-xrow is skipped by
  // CELLS_SCRIPT), up to MAX per section; only beyond that "Other defects (n)".
  var MAX = { proc: 20, fi: 10 };
  function addSlots(b, sec, n) {
    var list = b[sec], at = list[list.length - 1].trs;
    var after = at[at.length - 1];
    for (var k = 0; k < n; k++) {
      var t1 = TPL[0].cloneNode(true), t2 = TPL[1].cloneNode(true);
      [t1, t2].forEach(function (tr) {
        tr.classList.add("cb-xrow"); tr.setAttribute("data-h0", "32");
        [].forEach.call(tr.querySelectorAll("input"), function (i) { i.value = ""; i.readOnly = true; i.tabIndex = -1; });
      });
      t1.firstElementChild.textContent = String(list.length + 1);
      after.parentNode.insertBefore(t1, after.nextSibling);
      t1.parentNode.insertBefore(t2, t1.nextSibling);
      after = t2;
      var c1 = [].slice.call(t1.children), pi = c1.map(txt).indexOf("PROCESS");
      var s = { name: t1.querySelector('input[placeholder="Defect Name"]'), last: inp(c1[pi - 1]),
                process: grid(t1), child: grid(t2), trs: [t1, t2] };
      list.push(s); b.rows.push(s.process, s.child); b.extra.push(t1, t2);
    }
  }
  function dropSlots() {
    blocks.forEach(function (b) {
      b.extra.forEach(function (tr) { if (tr.parentNode) tr.parentNode.removeChild(tr); });
      b.extra = [];
      b.proc.length = b.n0.proc; b.fi.length = b.n0.fi; b.rows.length = b.n0.rows;
    });
  }
  // ---- row heights: the whole sheet in the shape of A3 landscape (inside 5 mm margins);
  // sign rows stay 24 px, no row under 15 px (then the print / PDF is scaled down to fit)
  var PAGE_W = 410, PAGE_H = 287, PX = 96 / 25.4;
  function fitRows() {
    var rows = [].slice.call(T.rows), sum = 0, keep = 0, KEEP = 24, MIN = 15;
    rows.forEach(function (tr) { if (tr.hasAttribute("data-keep")) keep++; else sum += +tr.getAttribute("data-h0") || 32; });
    var target = Math.round(1650 * PAGE_H / PAGE_W) - 4;
    var f = Math.max(MIN / 32, Math.min(1, (target - keep * KEEP) / (sum || 1))), acc = 0, done = 0;
    rows.forEach(function (tr) {
      if (tr.hasAttribute("data-keep")) { tr.style.height = KEEP + "px"; return; }
      acc += (+tr.getAttribute("data-h0") || 32) * f;
      var h = Math.max(MIN, Math.round(acc) - done); done += h;
      tr.style.height = h + "px";
    });
    // print: the sheet (measured at its own size) fitted on the page
    var root = document.documentElement, z0 = root.style.zoom;
    root.style.zoom = "";
    var r = T.getBoundingClientRect();
    root.style.zoom = z0;
    var z = Math.min(1, (PAGE_W * PX - 3) / (r.width || 1650), (PAGE_H * PX - 3) / (r.height || 1));
    var st = document.getElementById("cb-print-fit");
    if (st) st.textContent = "@media print{html{zoom:" + (Math.floor(z * 1000) / 1000) + " !important}" +
      "body{padding:0!important;margin:0!important;background:#fff!important}" +
      ".sheet-wrapper{padding:0!important;margin:0 auto!important;width:fit-content!important;box-shadow:none!important}}";
  }

  // ---- formula (2026-11-12, operator: "total rejection quantity me total ka
  // formula bhi check kar lena, naa ho toh lagaa dena"): each row's TOTAL = its
  // 31 days, TOTAL REJECTION QTY per day = all rows of the block, its TOTAL =
  // the month.  Recalculated on every entry; formula cells are read-only.
  function num(i) { if (!i) return NaN; var v = parseFloat(String(i.value).replace(/,/g, "")); return isNaN(v) ? NaN : v; }
  function fmtN(v) { return String(Math.round(v * 100) / 100); }
  function setF(i, v, tip) { if (!i) return; i.value = v; i.removeAttribute("data-cb-lock"); i.readOnly = true; i.classList.add("cb-f"); if (tip && !i.title) i.title = tip; }
  function recalc() {
    blocks.forEach(function (b) {
      if (!b.total) return;
      var dayT = [], any = [];
      b.rows.forEach(function (g) {
        var s = 0, has = false;
        g.days.forEach(function (td, d) {
          var v = num(inp(td));
          if (isNaN(v)) return;
          s += v; has = true; dayT[d] = (dayT[d] || 0) + v; any[d] = true;
        });
        setF(inp(g.total), has ? fmtN(s) : "", "Total of the row (formula)");
      });
      var tot = 0, hasT = false;
      b.total.days.forEach(function (td, d) {
        // 2026-12-22 (operator: "jis din koi defect input na ho toh total rejection qty me 0 auto fill ho
        // jaye and signature bhi ho jaye leader ke"): a finished shift that ran (>= RAN_MIN parts, Track
        // Record) with no quantity -> 0, so the leader's sign follows (dayHas).  Display only, never saved:
        // a Red Bin entry or a typed value later replaces it.
        var z = !any[d] && ranDay(b, d), i = inp(td);
        setF(i, any[d] ? fmtN(dayT[d]) : z ? "0" : "", "Total of the day (formula)");
        if (i) {
          if (z) { i.setAttribute("data-cb-auto0", "1"); i.title = "No defect recorded - 0 (auto)"; }
          else if (i.hasAttribute("data-cb-auto0")) { i.removeAttribute("data-cb-auto0"); i.title = "Total of the day (formula)"; }
        }
        if (any[d] || z) { tot += dayT[d] || 0; hasT = true; }
      });
      setF(inp(b.total.total), hasT ? fmtN(tot) : "", "Total of the month (formula)");
    });
    paintSign();
  }
  T.addEventListener("input", function (e) { if (e.target && e.target.tagName === "INPUT") recalc(); });
  // 2026-11-13: the day of each box (CELLS_SCRIPT locks all but today's)
  window.cbDateOf = function (el, P) {
    var td = el.closest && el.closest("td"), tr = td && td.parentNode;
    if (!tr || !T.contains(tr) || !P.y || !P.m) return "";
    var tds = tr.children, n = tds.length, i = [].indexOf.call(tds, td);
    if (n < 32 || i < n - 32 || i >= n - 1) return "";
    var d = i - (n - 32) + 1, dim = new Date(P.y, P.m, 0).getDate();
    return d <= dim ? cbYmd(P.y, P.m, d) : "X";
  };
  if (typeof window.clearSheet === "function") {
    var clear0 = window.clearSheet;
    window.clearSheet = function () { clear0(); recalc(); };
  }

  // ---- line leader's signature per day (2026-11-12, operator: "line leader
  // signature me signature auto fetch kar le jaise track record sheet me"):
  // the Track Record Sheet's data — the leader in Shift Allocation of each
  // shift that ran, signature image from Employee Master — posted in as `sign`
  var lastSign = null;
  // 2026-11-12 (operator): a signature only on a day that has a quantity in the
  // block (Red Bin or typed; a typed 0 counts) - never on an empty day.  Leader =
  // the Track Record day, else the leader saved in Shift Allocation (`leads`).
  function dayHas(b, k) {
    if (b.total) { var t = inp(b.total.days[k]); return !!(t && String(t.value).trim()); }
    return b.rows.some(function (g) { var i = inp(g.days[k]); return !!(i && String(i.value).trim()); });
  }
  // 2026-12-22: the shift of block b ran on day index k (Track Record: finished shift, D = parts)
  var RAN_MIN = 50;
  function ranDay(b, k) {
    var sg = lastSign;
    if (!sg || !sg.shifts) return false;
    var sh = String(b.shift ? b.shift.value : "").trim().toUpperCase();
    var v = (sg.shifts[sh] || {})[String(k + 1)];
    return !!(v && Number(v.D) >= RAN_MIN);
  }
  function fillSign(sg) { lastSign = sg; recalc(); }     // recalc: the auto 0s, then paintSign
  function paintSign() {
    var sg = lastSign;
    blocks.forEach(function (b) {
      if (!b.sign) return;
      var sh = String(b.shift ? b.shift.value : "").trim().toUpperCase();
      var days = (sg && sg.shifts && sg.shifts[sh]) || {}, leaders = (sg && sg.leaders) || {};
      var leads = (sg && sg.leads && sg.leads[sh]) || {};
      b.sign.days.forEach(function (td, k) {
        var box = inp(td);
        if (!box) return;
        var old = td.querySelector("img.cb-sign");
        if (old) td.removeChild(old);
        box.style.display = "";
        if (box.getAttribute("data-cb-sign")) { box.value = ""; box.title = ""; box.readOnly = box.hasAttribute("data-cb-lock"); box.removeAttribute("data-cb-sign"); }
        if (box.value) return;                       // typed by hand: kept
        if (!dayHas(b, k)) return;                   // no quantity that day: no signature
        var v = days[String(k + 1)], lid = (v && v.S1) || leads[String(k + 1)] || null;
        var L = lid ? leaders[lid] : null;
        if (L && L.signature) {
          var img = document.createElement("img");
          img.className = "cb-sign"; img.src = L.signature; img.alt = L.name || ""; img.title = L.name || "";
          img.style.cssText = "display:block;max-width:100%;max-height:21px;margin:0 auto;object-fit:contain";
          box.style.display = "none"; box.setAttribute("data-cb-sign", "1");
          td.insertBefore(img, box);
        } else if ((v && v.S1_name) || (L && L.name)) {
          box.value = (v && v.S1_name) || L.name; box.title = box.value;
          box.removeAttribute("data-cb-lock"); box.readOnly = true;          // auto signature: frozen
          box.setAttribute("data-cb-sign", "1");
        }
      });
    });
  }
  recalc();
  fitRows();

  // ---- writing: every cell this script fills is remembered and cleared before the next fill
  var filled = [];
  function put(td, val, cls, ids, title) {
    var i = inp(td);
    if (!i) return;
    i.value = val; i.removeAttribute("data-cb-lock"); i.readOnly = true;   // Red Bin value: frozen
    i.classList.add(cls || "cb-rj");
    if (ids && ids.length) {
      i.classList.add("cb-rj-link");
      i.setAttribute("data-ids", ids.join(","));
      i.setAttribute("data-title", title || "");
      i.title = (title || "") + " - click for the summary";
    }
    filled.push(i);
  }
  function reset() {
    filled.forEach(function (i) {
      i.value = ""; i.readOnly = i.hasAttribute("data-cb-lock");
      i.classList.remove("cb-rj", "cb-rj-name", "cb-rj-link");
      i.removeAttribute("data-ids"); i.removeAttribute("data-title"); i.removeAttribute("title");
    });
    filled = [];
  }
  function sum(rs) { var q = 0; rs.forEach(function (r) { q += Number(r.qty) || 0; }); return q; }
  function ids(rs) { return rs.map(function (r) { return r.id; }); }
  var DUE = { process: "Process", child: "Child Part", handling: "Abnormal Handling" };
  var monLabel = "";
  function dayTitle(d) { return d + " " + monLabel; }
  // one row of 31 days + total from a list of records
  function fillRow(g, rs, what, shift) {
    if (!g || !rs.length) return;
    var by = {};
    rs.forEach(function (r) { (by[r.day] = by[r.day] || []).push(r); });
    Object.keys(by).forEach(function (d) {
      var td = g.days[Number(d) - 1];
      if (td) put(td, String(sum(by[d])), "cb-rj", ids(by[d]), what + " - " + dayTitle(d) + " - Shift " + shift);
    });
    put(g.total, String(sum(rs)), "cb-rj", ids(rs), what + " - " + monLabel + " - Shift " + shift);
  }
  var last = null;
  function fill(rej) {
    fill0(rej);
    recalc();
    fitRows();
  }
  function fill0(rej) {
    reset();
    dropSlots();
    last = rej;
    if (!rej) return;
    var m = String(rej.month || "");
    monLabel = /^\\d{4}-\\d{2}$/.test(m) ? MONTHS[+m.slice(5, 7) - 1] + " " + m.slice(0, 4) : m;
    var recs = rej.records || [], prev = rej.last_month || [];
    blocks.forEach(function (b) {
      var sh = String(b.shift ? b.shift.value : "").trim().toUpperCase();
      if (!sh) return;
      var mine = recs.filter(function (r) { return String(r.shift || "").toUpperCase() === sh; });
      var mineLast = prev.filter(function (r) { return String(r.shift || "").toUpperCase() === sh; });
      ["proc", "fi"].forEach(function (sec) {
        if (!b[sec].length) return;
        var g = {};
        mine.forEach(function (r) {
          if (r.section !== sec || r.due === "handling") return;
          var k = r.defect || "(No defect name)";
          (g[k] = g[k] || { name: k, names: [k], recs: [] }).recs.push(r);
        });
        var list = Object.keys(g).map(function (k) { return g[k]; });
        list.sort(function (a, c) { return sum(c.recs) - sum(a.recs) || a.name.localeCompare(c.name); });
        var want = Math.min(list.length, Math.max(MAX[sec], b[sec].length));
        if (want > b[sec].length && TPL && TPL.length === 2) addSlots(b, sec, want - b[sec].length);
        var slots = b[sec];
        if (list.length > slots.length) {
          var keep = list.slice(0, slots.length - 1), rest = list.slice(slots.length - 1);
          var other = { name: "Other defects (" + rest.length + ")", names: [], recs: [] };
          rest.forEach(function (x) { other.names = other.names.concat(x.names); other.recs = other.recs.concat(x.recs); });
          list = keep.concat([other]);
        }
        list.forEach(function (grp, i) {
          var s = slots[i];
          put(s.name.parentNode, grp.name, "cb-rj-name", ids(grp.recs), grp.name + " - " + monLabel + " - Shift " + sh);
          var lq = 0;
          mineLast.forEach(function (r) {
            if (r.section === sec && r.due !== "handling" && grp.names.indexOf(r.defect || "(No defect name)") >= 0) lq += Number(r.qty) || 0;
          });
          if (lq && s.last) put(s.last.parentNode, String(lq), "cb-rj");
          ["process", "child"].forEach(function (due) {
            var rs = grp.recs.filter(function (r) { return r.due === due; });
            fillRow(due === "process" ? s.process : s.child, rs, grp.name + " (" + DUE[due] + ")", sh);
          });
        });
      });
      fillRow(b.abnormal, mine.filter(function (r) { return r.due === "handling"; }), "Defect due to abnormal handling", sh);
      fillRow(b.total, mine, "Total rejection", sh);
    });
  }
  // a click on a filled cell opens its rejections in the MES page
  T.addEventListener("click", function (e) {
    var i = e.target && e.target.closest ? e.target.closest("input.cb-rj-link") : null;
    if (!i) return;
    var list = String(i.getAttribute("data-ids") || "").split(",").filter(Boolean);
    if (!list.length) return;
    try { window.parent.postMessage({ type: "cb-rj-open", ids: list, title: i.getAttribute("data-title") || "" }, "*"); } catch (x) {}
  });
  // the shift boxes can be changed (e.g. C): fill again
  blocks.forEach(function (b) { if (b.shift) b.shift.addEventListener("change", function () { fill(last); fillSign(lastSign); }); });
  window.cbOnData = function (d, s) {
    var note = window.cbNote || function () {};
    var sg = d && d.sign;
    fillSign(s && s.line_id && sg && String(sg.line_id) === String(s.line_id) && sg.month === s.month ? sg : null);
    if (!s || !s.line_id) { fill(null); note("Select a line to fill the Red Bin rejections."); return; }
    var rej = d.rej;
    if (!rej || String(rej.line_id) !== String(s.line_id) || rej.month !== s.month) {
      fill(null);
      note(d.rejError ? d.rejError : d.rejLoading ? "Loading rejections..." : "");
      return;
    }
    fill(rej);
    if (!rej.rb_line) { note(rej.rb_zone ? "No Red Bin line matches this line." : "This line is not in the Red Bin portal."); return; }
    var n = (rej.records || []).length, q = sum(rej.records || []);
    note("Red Bin: " + String(rej.rb_zone || "").replace(/^Zone\\s*\\d+\\s*-\\s*/i, "") + " " + rej.rb_line +
         ((rej.shared_with || []).length ? " (also " + rej.shared_with.join(", ") + ")" : "") +
         " - " + (n ? q + " pcs in " + n + " rejection" + (n === 1 ? "" : "s") + ". Click a quantity for its summary." : "no rejection this month."));
  };
})();
</script>
"""

import json as _json
CELLS_SCRIPT = """
<script>
/* MES Control Board: auto-save what the user types or clicks (2026-11-12).
   Every input / text box / editable text / click mark of the sheet is keyed (its
   id, else its position) and, a moment after the user changes it, posted to the
   Control Board ("cb-cells-save"), which saves it for the sheet's line and
   period.  Saved entries come back as "cb-cells" and are put in again after
   every MES fill.  Values MES fills itself (read-only boxes) are never sent, and
   only the box the user changed is saved (no formula or MES values).
   2026-11-13 (operator): only TODAY can be entered.  The Control Board sends the
   line's production day ("today"), the day each saved value was entered ("set")
   and the period; the sheet says which day a box belongs to (window.cbDateOf:
   "YYYY-MM-DD", "W:<from>:<to>" for a weekly box, "" for the whole period,
   "X" never).  Everything else is locked (read-only, clicks blocked); today's
   boxes get an orange frame on screen (not in the PDF). */
(function () {
  if (window.__cbCells) return;
  window.__cbCells = true;
  var SKIP = ".toolbar, .no-print, .cb-hov, .cb-tip, .cb-xrow, .cb-mesadm";   // 2026-12-21: + Defect sheet extra rows, Track Record admin boxes
  var applying = false, canSave = false, scope = "", dirty = {}, timer = null, seq = 0, pend = {}, retry = {};
  var base = {}, init = null, applied = {};
  var mine = {};                            // 2026-12-07: {key: {v, t}} our own last saved value, kept 90 s
  var curInfo = null;                       // 2026-12-07: the info MES sent with the cells (5S, Q Chart)
  var today = "", setOn = {}, open = true, P = {}, noteAt = 0, admin = false;
  var reopen = [];                          // 2026-11-28: rejected weeks [[from, to]], open again
  // 2026-12-01 (operator): Safety Chart - today's box opens 5 min before the night shift (or its OT)
  // ends.  opensAt = local time (ms) it opens, from the Control Board; 0 = no hold.
  var opensAt = 0, opensWhy = "", openTimer = null;
  function skip(el) { return !!(el.closest && el.closest(SKIP)); }
  function isForm(el) { return /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName); }
  function isEdit(el) {
    if (el.hasAttribute && el.hasAttribute("data-cb-ce")) return true;      // ours, locked for now
    var a = el.getAttribute && el.getAttribute("contenteditable");
    if (a === "" || a === "true") { el.setAttribute("data-cb-ce", "1"); return true; }
    return false;
  }
  var lcss = document.createElement("style");
  lcss.textContent = "[data-cb-lock]{cursor:not-allowed!important}" +
    "[data-cb-lock]:focus{background:transparent!important;outline:none!important}" +
    ".cb-today.cb-screen{outline:2px solid #f59e0b!important;outline-offset:-2px}";
  document.head.appendChild(lcss);
  function two(n) { return (n < 10 ? "0" : "") + n; }
  window.cbYmd = function (y, m, d) { return y + "-" + two(m) + "-" + two(d); };
  function dmy(iso) { return iso ? iso.slice(8, 10) + "-" + iso.slice(5, 7) + "-" + iso.slice(0, 4) : ""; }
  function pinfo(period, kind) {
    var p = String(period || "");
    if (kind === "year" && /^\\d{4}$/.test(p)) return { kind: kind, y: +p };
    if (kind === "fy" && /^\\d{4}-\\d{2}$/.test(p)) return { kind: kind, y0: +p.slice(0, 4) };
    if (/^\\d{4}-\\d{2}$/.test(p)) return { kind: "month", y: +p.slice(0, 4), m: +p.slice(5, 7) };
    return {};
  }
  function dateOf(el) {
    try { return typeof window.cbDateOf === "function" ? String(window.cbDateOf(el, P) || "") : ""; }
    catch (err) { return "X"; }
  }
  function why(k, el) {                     // "" = may be changed, else the reason
    if (!today) return "";                  // older API without the day rule: as before
    if (!canSave) return scope ? "Saved copy: read-only" : "Pick a line in the Control Board filter to enter data";
    var dk = dateOf(el), w = /^W:(.{10}):(.{10})$/.exec(dk);
    if (dk === "X") return "This box cannot be filled";
    // 2026-11-14 (operator): a future day is never filled, admin included
    if ((/^\\d{4}-\\d{2}-\\d{2}$/.test(dk) && dk > today) || (w && w[1] > today)) return "Future dates cannot be filled";
    if (admin) return "";                   // admin: any earlier day too
    // 2026-11-28 (operator): a weekly sheet rejected by the section in-charge goes back to the line
    // leader — that week's day boxes open again until it is sent for approval again
    if (/^\\d{4}-\\d{2}-\\d{2}$/.test(dk) && reopen.some(function (r) { return r && r[0] <= dk && dk <= r[1]; })) return "";
    if (!open) return "Only today's entries (" + dmy(today) + ") can be made: this sheet is for another period";
    if (/^\\d{4}-\\d{2}-\\d{2}$/.test(dk) && dk !== today) return "Only today's column (" + dmy(today) + ") can be changed";
    if (opensAt && dk === today && Date.now() < opensAt) return opensWhy || "Not open yet";
    if (w && !(w[1] <= today && today <= w[2])) return "Only the current week's box can be signed";
    if (setOn[k] && setOn[k] < today) return "Entered on " + dmy(setOn[k]) + ": it cannot be changed";
    return "";
  }
  function setLock(el, reason) {
    var lock = !!reason;
    if (isForm(el)) {
      if (lock) {
        if (!el.readOnly || el.hasAttribute("data-cb-lock")) { el.readOnly = true; el.setAttribute("data-cb-lock", reason); }
      } else if (el.hasAttribute("data-cb-lock")) { el.removeAttribute("data-cb-lock"); el.readOnly = false; }
      if (el.tagName === "SELECT" || /^(checkbox|radio)$/i.test(el.type || "")) el.disabled = el.hasAttribute("data-cb-lock");
    } else if (el.hasAttribute("data-cb-ce")) {
      el.setAttribute("contenteditable", lock ? "false" : "true");
      if (lock) el.setAttribute("data-cb-lock", reason); else el.removeAttribute("data-cb-lock");
    } else if (lock) el.setAttribute("data-cb-lock", reason);
    else el.removeAttribute("data-cb-lock");
  }
  function lockAll() {
    var m = keyed();
    for (var k in m) {
      var el = m[k], r = why(k, el), mine = !r && !!today && dateOf(el) === today && !(isForm(el) && el.readOnly);
      setLock(el, r);
      el.classList.toggle("cb-today", mine);
      if (mine) el.classList.add("cb-screen");
    }
  }
  function lockNote(el, text) {
    var t = Date.now();
    if (t - noteAt < 1500) return;
    noteAt = t;
    status(text || el.getAttribute("data-cb-lock") || "Locked", "error");
  }
  // a locked click mark does nothing; a locked box says why
  document.addEventListener("click", function (e) {
    var t = e.target, el = t && t.closest ? t.closest("[data-cb-lock]") : null;
    if (!el && t && isForm(t) && t.readOnly && today && !skip(t) && !t.classList.contains("cb-rj-link")) {
      lockNote(t, "Filled automatically: it cannot be changed");      // MES value / formula
      return;
    }
    if (!el || skip(el)) return;
    if (!isForm(el) && !el.hasAttribute("data-cb-ce")) { e.stopPropagation(); e.preventDefault(); }
    lockNote(el);
  }, true);
  function keyed() {
    var m = {}, n = 0;
    [].forEach.call(document.querySelectorAll("input, textarea, select"), function (el) {
      if (skip(el) || el.classList.contains("cb-sel")) return;
      if (/^(button|submit|reset|file|hidden|image)$/i.test(el.type || "")) return;
      if (el.id) m["#" + el.id] = el; else m["f" + (n++)] = el;
    });
    var e = 0;
    [].forEach.call(document.querySelectorAll("[contenteditable]"), function (el) { if (!skip(el) && isEdit(el)) m["e" + (e++)] = el; });
    var k = 0;
    [].forEach.call(document.querySelectorAll("[onclick]"), function (el) {
      if (skip(el) || /^(BUTTON|A|INPUT|SELECT|TEXTAREA)$/.test(el.tagName) || (el.closest && el.closest("button"))) return;
      m["k" + (k++)] = el;
    });
    return m;
  }
  function read(el) {
    if (isForm(el)) return /^(checkbox|radio)$/i.test(el.type || "") ? (el.checked ? "1" : "") : String(el.value == null ? "" : el.value);
    if (isEdit(el)) return el.innerText;
    // our screen-only marks (today's frame) are not part of the saved value
    var c = String(el.className || "").replace(/(^|\\s)cb-(today|screen)(?=\\s|$)/g, " ").replace(/\\s+/g, " ").trim();
    return JSON.stringify({ c: c, s: el.getAttribute("data-state"), t: el.children.length ? null : el.textContent });
  }
  function write(el, v) {
    if (isForm(el)) {
      if (/^(checkbox|radio)$/i.test(el.type || "")) el.checked = v === "1"; else el.value = v;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else if (isEdit(el)) {
      el.innerText = v;
    } else {
      try {
        var o = JSON.parse(v);
        el.className = o.c || "";
        if (o.s == null) el.removeAttribute("data-state"); else el.setAttribute("data-state", o.s);
        if (o.t != null && !el.children.length) el.textContent = o.t;
      } catch (err) { /* not a mark */ }
    }
  }
  function snap(m) { var b = {}; for (var k in m) b[k] = read(m[k]); return b; }
  function status(text, state) {
    try { parent.postMessage({ type: "cb-cells-status", text: text, state: state || "" }, "*"); } catch (e) { /* no parent */ }
  }
  function apply(cells, sc) {
    var m = keyed();
    if (!init) init = snap(m);
    // 2026-12-07 (5S, operator: "kuchh right tick apne aap remove ho jate hai"): a change the user made that
    // is not saved yet (waiting for its 600 ms save, or on its way) keeps its value AND its "before", and a
    // copy older than the user's own last save is not put back over it.  Before, every incoming copy (the
    // echo after each save, the minute refresh) reset "before" to what was on screen, so a tick made within
    // ~1 s after another save looked saved and was never sent: 8-10 of 20 ticks lost at a reading pace.
    var same = sc === scope, now = Date.now(), held = {};
    if (same) {
      for (var kd in dirty) held[kd] = 1;
      for (var sq in pend) if (pend[sq]) for (var kq in pend[sq]) held[kq] = 1;
    }
    var shown = {};
    applying = true;
    try {
      if (sc !== scope) {                  // another line / period: its typed entries go
        for (var k0 in applied) if (!(k0 in cells) && m[k0] && init[k0] != null) {
          if (!(isForm(m[k0]) && m[k0].readOnly && !m[k0].hasAttribute("data-cb-lock"))) write(m[k0], init[k0]);
        }
        dirty = {};
      }
      for (var k in cells) {
        var el = m[k];
        shown[k] = cells[k];
        // MES has a value there (read-only, not by our lock): MES wins
        if (!el || (isForm(el) && el.readOnly && !el.hasAttribute("data-cb-lock"))) continue;
        if (held[k]) { shown[k] = read(el); continue; }                    // the user's change, still being saved
        var my = same ? mine[k] : null;
        if (my && now - my.t < 90000 && cells[k] !== my.v) { shown[k] = my.v; continue; }   // older than our save
        if (read(el) !== cells[k]) write(el, cells[k]);
      }
      // 2026-12-07: a sheet may give a click mark with NOTHING saved a default (window.cbDefaults: Q Chart green
      // on working days).  Applied here, before the "before" snapshot, so a default never counts as a change
      // (a toolbar click would otherwise try to save every default) — only the user's own change is saved.
      if (typeof window.cbDefaults === "function") {
        for (var kd2 in m) {
          if (kd2.charAt(0) !== "k" || (kd2 in cells) || held[kd2]) continue;
          try { window.cbDefaults(m[kd2], curInfo, P); } catch (err) { /* a default never breaks the sheet */ }
        }
      }
    } finally { applying = false; }
    if (!same) mine = {};
    scope = sc; applied = shown;
    var before = base;
    base = snap(keyed());
    if (same) for (var kh in dirty) { if (kh in before) base[kh] = before[kh]; else delete base[kh]; }
  }
  function mark(el) {
    if (applying || !el) return;
    var m = keyed();
    for (var k in m) if (m[k] === el) { dirty[k] = el; break; }
    clearTimeout(timer); timer = setTimeout(flush, 600);
  }
  function markAllMarks() {                // a button changed many marks at once (all safe / reset)
    if (applying) return;
    var m = keyed();
    for (var k in m) if (k.charAt(0) === "k" && read(m[k]) !== base[k]) dirty[k] = m[k];
    clearTimeout(timer); timer = setTimeout(flush, 600);
  }
  // 2026-12-14 (operator, Skill Matrix: "sheet par ek save button bhi laga de"): a sheet's Save button sends every box
  // that differs from what was last saved / loaded (a change the auto-save did not see is saved too).  Returns how many.
  window.cbSaveAll = function () {
    if (applying) return 0;
    var m = keyed(), n = 0;
    for (var k in m) {
      var el = m[k];
      if (!el.isConnected || (isForm(el) && el.readOnly)) continue;
      if (read(el) !== base[k]) { dirty[k] = el; n++; }
    }
    clearTimeout(timer);
    if (!n) {
      if (canSave) status("All saved", "done");
      else status(scope ? "Not saved: read-only" : "Not saved: pick a line in the Control Board filter", "error");
      return 0;
    }
    flush();
    return n;
  };
  function flush() {
    var ch = {}, any = false;
    for (var k in dirty) {
      var el = dirty[k];
      if (!el.isConnected || (isForm(el) && el.readOnly)) continue;
      var v = read(el);
      if (v !== base[k]) { ch[k] = v; any = true; }
    }
    dirty = {};
    if (!any) return;
    if (!canSave) { status(scope ? "Not saved: read-only" : "Not saved: pick a line in the Control Board filter", "error"); return; }
    var s = ++seq, m2 = keyed(), dts = {};
    for (var k3 in ch) dts[k3] = m2[k3] ? dateOf(m2[k3]) : "";
    pend[s] = ch;
    status("Saving…", "busy");
    parent.postMessage({ type: "cb-cells-save", seq: s, changes: ch, dates: dts, scope: scope }, "*");
  }
  document.addEventListener("input", function (e) {
    var t = e.target;
    if (!t || skip(t)) return;
    if (isForm(t)) mark(t);
    else { var ce = t.closest && t.closest("[contenteditable]"); if (ce && isEdit(ce)) mark(ce); }
  }, true);
  document.addEventListener("change", function (e) { var t = e.target; if (t && isForm(t) && !skip(t) && !t.classList.contains("cb-sel")) mark(t); }, true);
  document.addEventListener("click", function (e) {      // bubble phase: after the sheet's own onclick
    var t = e.target, el = t && t.closest ? t.closest("[onclick]") : null;
    // 2026-12-14 (operator, Skill Matrix: "auto me data save nahi ho raha hai"): the sheet's own onclick may redraw the
    // box it is on (Skill Matrix circle: innerHTML) - the tapped node is then out of the page with no box above it, and
    // the tap was never saved (only taps on the cell's edge were).  The box is found on the path the click took.
    if (!el && t && t.isConnected === false && e.composedPath) {
      var pth = e.composedPath();
      for (var pi = 0; pi < pth.length; pi++) {
        var pe = pth[pi];
        if (pe && pe.nodeType === 1 && pe.hasAttribute("onclick")) { if (pe.isConnected) el = pe; break; }
      }
    }
    if (!el) return;
    // a button (toolbar too: "Mark all safe", reset) may change many marks at once
    if (/^(BUTTON|A)$/.test(el.tagName) || el.closest("button")) { setTimeout(markAllMarks, 0); return; }
    if (skip(el)) return;
    mark(el);
  });
  // the sheet's own Clear button (removed 2026-11-13; the server refuses a clear now)
  if (false && typeof window.clearSheet === "function") {
    var clear0 = window.clearSheet;
    window.clearSheet = function () {
      var conf0 = window.confirm, said = false;
      window.confirm = function (msg) { said = conf0.call(window, msg); return said; };
      try { clear0.apply(this, arguments); } finally { window.confirm = conf0; }
      if (said && canSave) {
        var s = ++seq;
        pend[s] = null;
        status("Clearing…", "busy");
        parent.postMessage({ type: "cb-cells-save", seq: s, changes: {}, clear: true, scope: scope }, "*");
      }
    };
  }
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent) return;
    if (d.type === "cb-cells") {
      canSave = !!d.canSave;
      today = /^\\d{4}-\\d{2}-\\d{2}$/.test(d.today || "") ? d.today : "";
      setOn = d.set || {};
      open = d.open !== false;
      admin = !!d.admin;
      reopen = Array.isArray(d.reopen) ? d.reopen : [];
      opensAt = +d.opensAt || 0;
      opensWhy = String(d.opensWhy || "");
      clearTimeout(openTimer);
      if (opensAt > Date.now()) openTimer = setTimeout(lockAll, Math.min(opensAt - Date.now() + 500, 86400000));
      P = pinfo(d.period, d.pkind);
      curInfo = d.info || null;
      apply(d.cells || {}, String(d.scope || ""));
      lockAll();
    } else if (d.type === "cb-cells-ack") {
      var ch = pend[d.seq];
      delete pend[d.seq];
      if (d.ok) {
        if (ch) for (var k in ch) { base[k] = ch[k]; if (today && String(ch[k]).trim()) setOn[k] = setOn[k] || today; mine[k] = { v: ch[k], t: Date.now() }; }
        status("Saved", "done");
      } else if (d.locked) {                  // the day rule said no: put the saved value back
        status("Not saved: " + (d.error || "locked"), "error");
        if (ch) {
          var m1 = keyed();
          applying = true;
          try { for (var k1 in ch) if (m1[k1] && base[k1] != null) write(m1[k1], base[k1]); }
          finally { applying = false; }
          lockAll();
        }
      } else {
        status("Not saved: " + (d.error || "error"), "error");
        if (ch) {                             // try again once after 5 s
          var m = keyed();
          for (var k2 in ch) if (m[k2] && !retry[k2]) { retry[k2] = 1; dirty[k2] = m[k2]; }
          clearTimeout(timer); timer = setTimeout(function () { flush(); retry = {}; }, 5000);
        }
      }
    }
  });
})();
</script>
"""

# 2026-11-13 (operator: manual entries only for today): which day each box of
# these sheets belongs to, for CELLS_SCRIPT's lock.  "" = the whole period.
DATE_5S = """
<script>
(function () {
  // day cells = the last 31 cells of a row; VERIFIED BY = weekly boxes "Week n"
  window.cbDateOf = function (el, P) {
    if (!P.y || !P.m) return "";
    var dim = new Date(P.y, P.m, 0).getDate(), wk = /^Week (\\d)$/.exec(el.placeholder || "");
    if (wk) {
      var a = 7 * (+wk[1]) - 6, b = +wk[1] === 5 ? dim : Math.min(dim, 7 * (+wk[1]));
      return a > dim ? "X" : "W:" + cbYmd(P.y, P.m, a) + ":" + cbYmd(P.y, P.m, b);
    }
    var td = el.tagName === "TD" ? el : (el.closest && el.closest("td")), tr = td && td.parentNode;
    if (!tr || !document.getElementById("checkSheetTable").contains(tr)) return "";
    var tds = tr.children, n = tds.length, i = [].indexOf.call(tds, td);
    if (n < 32 || i < n - 31) return "";
    var d = i - (n - 31) + 1;
    return d <= dim ? cbYmd(P.y, P.m, d) : "X";
  };
})();
</script>
"""
DATE_SAFETY = """
<script>
(function () {
  // the chart is a cross of month blocks without month tags: a day box belongs to
  // the nearest month label in its row band (DEC / APR / NOV / MAY / OCT / JUN at
  // the sides) or its column band (JAN FEB MAR above, SEP AUG JULY below).
  // Checked: every month must get exactly its days, else every box stays locked.
  var MON = { JAN: 1, FEB: 2, MAR: 3, APR: 4, MAY: 5, JUN: 6, JUL: 7, JULY: 7, AUG: 8, SEP: 9, OCT: 10, NOV: 11, DEC: 12 };
  var NEED = [0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], map = null;
  function build() {
    var body = document.getElementById("safetyBody");
    if (!body) return null;
    var labs = [];
    [].forEach.call(body.querySelectorAll("td"), function (td) {
      var t = td.textContent.replace(/[\\s.]/g, "").toUpperCase();
      if (MON[t] && !td.querySelector(".day-box")) labs.push({ m: MON[t], r: td.getBoundingClientRect() });
    });
    var out = new Map(), cnt = {};
    [].forEach.call(body.querySelectorAll(".day-box"), function (b) {
      var r = b.getBoundingClientRect(), cx = (r.left + r.right) / 2, cy = (r.top + r.bottom) / 2, best = 0, bd = 1e9;
      labs.forEach(function (L) {
        var d = null;
        if (cy >= L.r.top && cy <= L.r.bottom) d = cx < L.r.left ? L.r.left - cx : (cx > L.r.right ? cx - L.r.right : 0);
        else if (cx >= L.r.left && cx <= L.r.right) d = cy < L.r.top ? L.r.top - cy : cy - L.r.bottom;
        if (d !== null && d < bd) { bd = d; best = L.m; }
      });
      var day = parseInt(b.textContent, 10);
      if (best && day) { out.set(b, [best, day]); cnt[best] = (cnt[best] || 0) + 1; }
    });
    for (var m = 1; m <= 12; m++) if (cnt[m] !== NEED[m]) { console.error("safety chart: month map failed", JSON.stringify(cnt)); return null; }
    return out;
  }
  window.cbDateOf = function (el, P) {
    if (!el.classList || !el.classList.contains("day-box")) return "";
    if (!map) map = build();
    if (!map || !P.y) return "X";
    var md = map.get(el);
    return md ? cbYmd(P.y, md[0], md[1]) : "X";
  };
  // 2026-11-14: YEAR = the chart's year (the Control Board date), filled by MES
  var yearBox = null;
  [].forEach.call(document.querySelectorAll("#safetyBody td"), function (td) {
    if (!yearBox && /^YEAR\\s*:-?$/i.test(td.textContent.replace(/\\s+/g, " ").trim())) yearBox = td.querySelector("input");
  });
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!yearBox || !d || e.source !== window.parent || d.type !== "cb-cells") return;
    var y = /^\\d{4}$/.test(String(d.period || "")) ? String(d.period) : "";
    if (!y) return;
    yearBox.value = y;
    yearBox.readOnly = true;
    window.cbTitleExtra = y;
    yearBox.removeAttribute("data-cb-lock");
  });
})();
</script>
"""
DATE_Q = """
<script>
(function () {
  // bubbles carry their day; the month is their month-container.  Financial
  // year: April-December in the first year, January-March in the next.
  var M = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST",
           "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"];
  window.cbDateOf = function (el, P) {
    if (!el.classList || !el.classList.contains("bubble")) return "";
    var mc = el.closest(".month-container"), m = mc ? M.indexOf(String(mc.getAttribute("data-month") || "").toUpperCase()) + 1 : 0;
    var d = +el.getAttribute("data-day");
    if (!m || !d || !P.y0) return "X";
    var y = m >= 4 ? P.y0 : P.y0 + 1;
    return d <= new Date(y, m, 0).getDate() ? cbYmd(y, m, d) : "X";
  };
})();
</script>
"""



# 2026-11-17 — Change Information Note SAVED and linked (Phase2/routers/
# control_board_cin.py): every box gets its key by position (the format is
# fixed: 82 boxes — keep in step with control_board_cin.FORM_KEYS); the two
# YES/NO tick boxes of Part B become a YES / NO choice.  Data = cb-data {cin:
# GET /api/control-board/cin/<id>} (fields, locks per box, signatures); every
# change is posted as "cb-cin-save" {id, changes} and answered "cb-cin-ack"
# {ok, cin}.  Opened on its own (no MES data) it stays a plain blank form.
_CIN_Q = ["q%d.%s" % (n, c) for i in range(1, 8) for n in (i, i + 7) for c in ("date", "shift", "ok", "ng")]
CIN_KEYS = (["part_name", "model", "cust_part_no", "issue_date", "tbdi_part_no", "shift", "start_batch",
             "originator", "cp_man", "cp_machine", "cp_material", "cp_method", "cp_tool", "cp_others",
             "details", "child_part", "supplier", "acceptance", "cust_intimation", "qa_remarks"]
            + _CIN_Q + ["end_batch", "qty_produced", "ng_qty", "retro", "comments", "termination_date"])
CIN_STYLE = """
<style>
/* MES: Change Information Note (saved) */
.sheet-wrapper select.cb-yn { font: inherit; font-size: 13px; font-weight: bold; color: #000; border: 1px solid #94a3b8;
  border-radius: 3px; padding: 1px 2px; background: #fff; }
.sheet-wrapper select.cb-yn:disabled { opacity: 1; color: #000; }
.sheet-wrapper select.cb-yn { __SEL_ARROW__; padding-right: 15px; }   /* 2026-11-26: small arrow (SEL_ARROW) */
.sheet-wrapper select.cb-yn::-ms-expand { display: none; }
.sheet-wrapper select.cb-yn:disabled { background-image: none; padding-right: 2px; }
@media print { .sheet-wrapper select.cb-yn { background-image: none; } }
.sheet-wrapper td.cb-miss.cb-screen { background: #fff1f2; }
.sheet-wrapper td.cb-lockd.cb-screen input, .sheet-wrapper td.cb-lockd.cb-screen textarea { cursor: not-allowed; }
.sheet-wrapper td.cb-lockd.cb-screen input:focus, .sheet-wrapper td.cb-lockd.cb-screen textarea:focus { background: transparent; }
.sheet-wrapper .cb-signv { position: absolute; bottom: 2px; font-weight: bold; font-size: 12px; }
.sheet-wrapper .cb-signv img { display: block; max-height: 34px; max-width: 150px; object-fit: contain; }
/* 2026-11-19 (operator): every entry in CAPITALS */
.sheet-wrapper input[type="text"], .sheet-wrapper input:not([type]), .sheet-wrapper textarea { text-transform: uppercase; }
/* 2026-11-19 (operator): each SIGN label moved left with its own sign box (the signature goes in it) */
.sheet-wrapper .sign-box { height: auto; min-height: 90px; padding-bottom: 54px !important; }
.sheet-wrapper .sign-text.cb-signrow { display: flex; align-items: flex-end; gap: 8px; right: 10px; bottom: 5px; }
.sheet-wrapper .cb-signrow-inline { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.sheet-wrapper .cb-signlab { font-weight: bold; font-size: 12px; white-space: nowrap; padding-bottom: 2px; }
.sheet-wrapper .cb-signslot { display: inline-flex; align-items: center; justify-content: center; width: 170px; height: 42px;
  border: 1px solid #64748b; border-radius: 3px; background: #fff; overflow: hidden; }
.sheet-wrapper .cb-signslot img { max-width: 164px; max-height: 38px; object-fit: contain; }
.sheet-wrapper .cb-signslot .cb-signname { font-weight: bold; font-size: 12px; text-transform: uppercase; }
/* 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the admin's x on the note's last sign (screen only) */
.sheet-wrapper .cb-signslot { position: relative; }
.sheet-wrapper .cb-sdel { display: none; }
.sheet-wrapper .cb-sdel.cb-screen { display: flex; position: absolute; top: 1px; right: 1px; width: 15px; height: 15px; box-sizing: border-box;
  align-items: center; justify-content: center; border: 1px solid #c30010; border-radius: 50%; background: #fff; color: #c30010;
  font: bold 12px/1 Arial, Helvetica, sans-serif; cursor: pointer; user-select: none; }
.sheet-wrapper .cb-sdel.cb-screen:hover { background: #c30010; color: #fff; }
@media print { .sheet-wrapper .cb-sdel { display: none !important; } }
/* 2026-11-19: Submit to Quality (toolbar, screen only) */
.toolbar button.cb-cin-sub { background: #15803d; color: #fff; border: 1px solid #15803d; white-space: nowrap; }
.toolbar button.cb-cin-sub:disabled { opacity: .5; cursor: not-allowed; }
.toolbar button.cb-cin-sub.done { background: #dcfce7; color: #15803d; border-color: #86efac; opacity: 1; cursor: default; }
/* 2026-12-22 (operator): a ticked CHANGING POINT box showed pale grey (a locked checkbox) - now a clear black box + black tick */
.sheet-wrapper .checkbox-label input[type="checkbox"] { -webkit-appearance: none; appearance: none; width: 18px; height: 18px;
  flex: 0 0 18px; margin: 0 6px 0 0; border: 2px solid #111; border-radius: 3px; background: #fff center / 16px 16px no-repeat;
  opacity: 1; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.sheet-wrapper .checkbox-label input[type="checkbox"]:checked { background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M3 8.4l3.3 3.3L13.2 4.6' fill='none' stroke='black' stroke-width='2.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E"); }
.sheet-wrapper .checkbox-label input[type="checkbox"]:focus-visible { outline: 2px solid #2563eb; outline-offset: 1px; }
</style>
"""
CIN_SCRIPT = """
<script>
/* MES: Change Information Note - saved; linked to the Operator sheet, the 4M sheet and Quality. */
(function () {
  var KEYS = __KEYS__;
  var wrap = document.querySelector(".sheet-wrapper");
  if (!wrap) return;
  var list = [].slice.call(wrap.querySelectorAll("input, textarea"));
  if (list.length !== KEYS.length) { try { console.warn("CIN: " + list.length + " boxes, expected " + KEYS.length); } catch (x) {} return; }
  var box = {};
  list.forEach(function (el, i) { el.setAttribute("data-k", KEYS[i]); box[KEYS[i]] = el; });
  ["acceptance", "cust_intimation"].forEach(function (k) {         // the YES/NO tick box -> YES / NO
    var cb = box[k], sel = document.createElement("select");
    sel.className = "cb-yn"; sel.setAttribute("data-k", k);
    sel.innerHTML = '<option value=""></option><option value="YES">YES</option><option value="NO">NO</option>';
    cb.parentNode.replaceChild(sel, cb); box[k] = sel;
  });
  var bar = document.querySelector(".toolbar > div"), title = bar && bar.querySelector("strong");
  var noteEl = document.createElement("span");
  noteEl.style.cssText = "margin-left:14px;font-size:12px;font-weight:600;color:#475569";
  if (bar) bar.appendChild(noteEl);
  // 2026-11-22 (operator): inside the MES frame (#cbh=1 -> html.cb-hosted, cb-pdf.js)
  // the sheet's own top row is not shown: the MES header already has the note's
  // number, line, date and status, Save PDF and Print, and now also Submit to
  // Quality and these messages (saving, saved, what to fill), posted to it here.
  var hosted = document.documentElement.classList.contains("cb-hosted");
  if (hosted) {
    var tbar = document.querySelector(".toolbar"); if (tbar) tbar.style.display = "none";
    document.documentElement.classList.add("cb-ownbar");   // cb-pdf.js's row mirror leaves this sheet alone
  }
  function tell(m) { if (hosted) { try { window.parent.postMessage(m, "*"); } catch (x) { /* gone */ } } }
  function note(t, bad) {
    noteEl.textContent = t || ""; noteEl.style.color = bad ? "#b91c1c" : "#475569";
    if (hosted && (bad || t !== status())) {   // the plain status is in the header line already
      var s = t || "", st = status();          // ... so it is cut off here ("Saved 10:50")
      if (st && s.length > st.length && s.slice(-st.length) === st) s = s.slice(0, -st.length).replace(/ \\u00b7 $/, "");
      if (/^Fill first: /.test(s)) s = "Fill first: the boxes listed above";
      tell({ type: "cb-cells-status", text: s, state: bad ? "error" : /\\u2026$/.test(s) ? "busy" : "ok" });
    }
  }
  window.cbNote = note;
  function two(n) { return (n < 10 ? "0" : "") + n; }
  // signatures: the originator (who submitted Part A), QA (who gave the feedback) and
  // the closing QA (who entered the termination date).  2026-11-19 (operator): every
  // SIGN label sits left of its own sign box, and the signature goes in the box.
  function slot(host, text) {
    if (!host) return null;
    host.classList.add("cb-signrow");
    host.innerHTML = '<span class="cb-signlab">' + text + '</span><span class="cb-signslot"></span>';
    return host.querySelector(".cb-signslot");
  }
  var labels = wrap.querySelectorAll(".sign-text");
  var spA = slot(labels[0], "ORIGINATOR SIGN :-"), spQ = slot(labels[1], "QA SIGN :-");
  var qaEnd = [].filter.call(wrap.querySelectorAll("td"), function (td) { return td.textContent.trim() === "QA SIGN"; })[0], spE = null;
  if (qaEnd) {
    var row = document.createElement("div"); row.className = "cb-signrow-inline";
    qaEnd.textContent = ""; qaEnd.style.paddingRight = "10px"; qaEnd.appendChild(row);
    spE = slot(row, "QA SIGN :-");
  }
  function putSign(sp, sg, which) {
    if (!sp) return;
    sp.innerHTML = "";
    if (!sg) return;
    if (sg.signature) { var im = document.createElement("img"); im.src = sg.signature; im.alt = sg.name || ""; im.title = sg.name || ""; sp.appendChild(im); }
    else { var nm = document.createElement("span"); nm.className = "cb-signname"; nm.textContent = sg.name || ""; sp.appendChild(nm); }
    // 2026-12-18: the admin deletes the note's last sign (the MES page asks, takes the delete password, deletes it)
    if (which && cin && cin.can_unsign === which && !cin.readonly) {
      var x = document.createElement("span");
      x.className = "cb-sdel cb-screen"; x.setAttribute("role", "button"); x.setAttribute("data-delete", "icon");
      x.textContent = "\u00d7"; x.title = "Delete this sign (admin)";
      x.addEventListener("click", function (e) {
        e.preventDefault(); e.stopPropagation();
        try { window.parent.postMessage({ type: "cb-cin-unsign", id: cin.id, which: which }, "*"); } catch (y) { /* gone */ }
      });
      sp.appendChild(x);
    }
  }
  var on = false, cin = null, dirty = {}, ver = {}, sentVer = {}, inflight = false, seq = 0, timer = null, waiting = {};
  // 2026-11-26 (operator): Quality's boxes are never saved letter by letter \\u2014 Part B is
  // saved by "Approve" (with the QA sign), the comments by "Approve & Close"
  var HOLD = { acceptance: 1, cust_intimation: 1, qa_remarks: 1, comments: 1 }, held = {};
  function val(k) { var el = box[k]; return !el ? "" : el.type === "checkbox" ? (el.checked ? "1" : "") : String(el.value || ""); }
  function isText(el) { return el && el.tagName !== "SELECT" && el.type !== "checkbox"; }
  function setVal(k, v) {
    var el = box[k]; if (!el) return;
    if (el.type === "checkbox") { el.checked = v === "1"; return; }
    v = String(v || ""); if (isText(el)) v = v.toUpperCase();            // 2026-11-19: CAPITALS
    if (el.value !== v) el.value = v;
  }
  function caps(el) {                                                  // typed text -> CAPITALS, caret kept
    if (!isText(el)) return;
    var up = el.value.toUpperCase();
    if (up === el.value) return;
    var a = el.selectionStart, b = el.selectionEnd;
    el.value = up;
    try { el.setSelectionRange(a, b); } catch (x) { /* not focusable */ }
  }
  // 2026-11-20: cin.readonly = opened from Historical Data -> every box read-only (admin too)
  function lockOf(k) { return (on && cin && (cin.readonly ? "Historical record: read-only" : (cin.locks && cin.locks[k]))) || ""; }
  var REQA = [], REQB = [], REQS = [], CP = ["cp_man", "cp_machine", "cp_material", "cp_method", "cp_tool", "cp_others"];
  // 2026-11-19 (operator): Part A goes to Quality with "Submit to Quality", only when
  // every compulsory box is filled (not CUSTOMER / TBDI PART NO; child part and
  // supplier only for a MATERIAL change)
  var LAB = { part_name: "Part name", model: "Model", issue_date: "Issue date", shift: "Shift",
              start_batch: "Start batch code", originator: "Originator name", details: "Details of changing points",
              child_part: "Child part name", supplier: "Supplier name" };
  function reqA() { return REQA.concat(val("cp_material") === "1" ? REQS : []); }
  function missA() {
    var m = reqA().filter(function (k) { return !core(k); }).map(function (k) { return LAB[k] || k; });
    if (!CP.some(function (k) { return val(k) === "1"; })) m.push("Changing point (tick one)");
    return m;
  }
  // 2026-11-17 (operator): the details always start "AT <LINE> - " (P, from MES)
  var P = "", detLast = "";
  function core(k) {
    var v = val(k).trim(), p = P.trim();
    if (k === "details" && p && v.toUpperCase().indexOf(p.toUpperCase()) === 0) v = v.slice(p.length).replace(/^[\\s\\-:,.]+/, "");
    return v;
  }
  if (box.details) {
    box.details.addEventListener("focus", function () {
      var el = box.details;
      if (on && P && !el.value && !lockOf("details")) el.value = P;
      detLast = el.value;
    });
    box.details.addEventListener("input", function () {
      var el = box.details;
      if (!on || !P) return;
      if (el.value.toUpperCase().indexOf(P.toUpperCase()) !== 0) {
        el.value = detLast.toUpperCase().indexOf(P.toUpperCase()) === 0 ? detLast : P;
        try { el.setSelectionRange(el.value.length, el.value.length); } catch (x) {}
        note("The details always start with \\u201c" + P.trim() + "\\u201d", true);
      }
      detLast = el.value;
    });
  }
  // a note always keeps one CHANGING POINT ticked (operator: no note without a tick)
  CP.forEach(function (k) {
    var el = box[k];
    if (!el) return;
    el.addEventListener("change", function (e) {
      if (!on || el.checked || CP.some(function (k2) { return val(k2) === "1"; })) return;
      if (!CP.some(function (k2) { return ((cin && cin.fields) || {})[k2] === "1"; })) return;   // none ticked yet
      el.checked = true; e.stopImmediatePropagation();
      note("At least one changing point must stay ticked", true);
    });
  });
  function paint() {
    var f = (cin && cin.fields) || {}, st = cin ? cin.status : "";
    KEYS.forEach(function (k) {                       // values first, then the marks that depend on them
      var el = box[k];
      if (el && on && !dirty[k] && !held[k] && el !== document.activeElement) {
        setVal(k, f[k] || "");
        if (k === "details" && P && !el.value) el.value = P;      // the fixed start, nothing typed yet
        if (k === "details") detLast = el.value;
      }
    });
    var noCp = !CP.some(function (k) { return val(k) === "1"; });
    var due = (cin && cin.due_q) || [];
    KEYS.forEach(function (k) {
      var el = box[k];
      if (!el) return;
      var why = lockOf(k), td = el.closest("td");
      if (el.tagName === "SELECT" || el.type === "checkbox") el.disabled = !!why;
      else el.readOnly = !!why;
      el.tabIndex = why ? -1 : 0;
      el.title = why;
      if (td) {
        td.classList.add("cb-screen");
        td.classList.toggle("cb-lockd", !!why);
        var need = on && ((st === "A_PENDING" && (reqA().indexOf(k) >= 0 || (noCp && CP.indexOf(k) >= 0)))
                          || (st === "QA_PENDING" && cin.can_approve && REQB.indexOf(k) >= 0)
                          // 2026-11-24: the monitoring days' OK / NG qty (from their shift on), then the closing part
                          || (cin.can_end && (due.indexOf(k) >= 0 || (cin.span_ready && END_KEYS.indexOf(k) >= 0)))
                          || (st === "END_PENDING" && cin.can_close && k === "comments"));
        td.classList.toggle("cb-miss", !!(need && !core(k)));
      }
    });
    var sg = (cin && cin.signs) || {};
    putSign(spA, on ? sg.originator : null, "originator");
    putSign(spQ, on ? sg.qa : null, "qa");
    putSign(spE, on ? sg.qa_end : null, "qa_end");
    if (title) title.textContent = "CHANGE INFORMATION NOTE (CIN)" + (on && cin ? " \\u00b7 " + cin.no : "");
    paintSub();
  }
  // the button sits first in the toolbar's button group
  var btnBox = document.querySelectorAll(".toolbar > div")[1] || bar;
  var sub = document.createElement("button");
  sub.type = "button"; sub.className = "cb-cin-sub"; sub.textContent = "Submit to Quality"; sub.style.display = "none";
  if (btnBox) btnBox.insertBefore(sub, btnBox.firstChild);
  var subWait = false, subSeq = 0;
  function dm(iso) { var m = /^(\\d{4})-(\\d{2})-(\\d{2})T(\\d{2}:\\d{2})/.exec(String(iso || "")); return m ? m[3] + "-" + m[2] + " " + m[4] : ""; }
  function paintSub() { paintSub0(); tellSub(); }
  function tellSub() {                    // the header's Submit to Quality button mirrors this one
    if (!hosted) return;
    var show = sub.style.display !== "none", done = /done/.test(sub.className);
    tell({ type: "cb-cin-sub", show: show, text: sub.textContent, title: sub.title, done: done, wait: subWait,
           missing: show && !done && on && !!cin ? missFor(stageOf()).length > 0 : false });
  }
  // 2026-11-24 (operator): after Part A, the closing part — the 7 / 3 monitoring days'
  // OK / NG qty, end batch code, qty produced, NG qty — and as soon as RETROACTIVE
  // CHECK STATUS is filled the button reads "Send to Quality" (stage "end")
  var END_KEYS = ["end_batch", "qty_produced", "ng_qty", "retro"];
  var LABE = { end_batch: "End batch code", qty_produced: "Qty produced", ng_qty: "NG qty",
               retro: "Retroactive check status (OK/NG)" };
  function stageOf() {
    if (!cin) return "a";
    if (cin.end_sent) return "close";              // 2026-11-26: Quality's "Approve & Close"
    if (cin.can_approve) return "b";               // 2026-11-26: Quality's "Approve" (Part B)
    return cin.submitted ? "end" : "a";
  }
  function missB() {
    var m = [];
    if (!val("acceptance")) m.push("Change acceptance (YES / NO)");
    if (!val("qa_remarks").trim()) m.push("QA remarks (confirmation method)");
    return m;
  }
  function missFor(stg) {
    return stg === "b" ? missB() : stg === "close" ? (val("comments").trim() ? [] : ["Comments"])
         : stg === "end" ? missEnd() : missA();
  }
  function missEnd() {
    var m = [], rowSeen = {};
    if (cin && !cin.span_ready) m.push("Monitoring runs until day " + (cin.span_of || 1) + " (now day " + (cin.span_days || 1) + ")");
    ((cin && cin.required_end) || []).forEach(function (k) {
      if (val(k).trim()) return;
      var q = /^q(\d+)\.(ok|ng)$/.exec(k);
      if (!q) { m.push(LABE[k] || k); return; }
      if (rowSeen[q[1]]) return;
      rowSeen[q[1]] = 1;
      var sh = val("q" + q[1] + ".shift");
      m.push("OK / NG qty " + (val("q" + q[1] + ".date") || "row " + q[1]) + (sh ? " (" + sh + ")" : ""));
    });
    return m;
  }
  function endReady() { return !!(cin && cin.can_end && val("retro").trim()); }
  function paintSub0() {
    // 2026-11-26 (operator): Historical Data admin edit (cin.edit_only) = entries saved, no Submit /
    // Approve / Send to Quality button or prompt
    if (!on || !cin || cin.readonly || cin.edit_only) { sub.style.display = "none"; return; }
    if (cin.status === "CLOSED") {
      var qe = (cin.signs && cin.signs.qa_end) || {};
      sub.style.display = ""; sub.disabled = true; sub.className = "cb-cin-sub done";
      sub.textContent = "\\u2713 Approved & closed"; sub.title = qe.name ? "Closed by " + qe.name : ""; return;
    }
    if (cin.end_sent && cin.can_close) {           // Quality: the button shows once a comment is written
      if (!val("comments").trim()) { sub.style.display = "none"; return; }
      sub.style.display = ""; sub.className = "cb-cin-sub"; sub.disabled = subWait;
      sub.textContent = subWait ? "Saving\\u2026" : "Approve & Close";
      sub.title = "Save the comments and close the note (termination date = end batch code)"; return;
    }
    if (cin.can_approve) {
      var mb = missB();
      sub.style.display = ""; sub.className = "cb-cin-sub"; sub.disabled = subWait || mb.length > 0;
      sub.textContent = subWait ? "Saving\\u2026" : "\\u2713 Approve";
      sub.title = mb.length ? "Fill first: " + mb.join(", ") : "Save Part B with your sign; the note goes back to production";
      return;
    }
    if (cin.end_sent) {
      sub.style.display = ""; sub.disabled = true; sub.className = "cb-cin-sub done";
      sub.textContent = "\\u2713 Sent to Quality for closing" + (cin.end_at ? " " + dm(cin.end_at) : "");
      sub.title = cin.end_by ? "Sent by " + cin.end_by : ""; return;
    }
    if (cin.submitted && endReady()) {
      var me = missEnd();
      sub.style.display = ""; sub.className = "cb-cin-sub";
      sub.textContent = subWait ? "Sending\\u2026" : "Send to Quality";
      sub.disabled = subWait || me.length > 0;
      sub.title = me.length ? "Fill first: " + me.join(", ") : "Send the closing part to Quality";
      return;
    }
    if (cin.submitted) {
      sub.style.display = ""; sub.disabled = true; sub.className = "cb-cin-sub done";
      if (cin.part_b_at) {                         // 2026-11-26: approved -> production's OK / NG next
        sub.textContent = "\\u2713 Approved by Quality";       // 2026-12-18 (operator): no approval date / time
        sub.title = cin.part_b_by ? "Approved by " + cin.part_b_by : ""; return;
      }
      sub.textContent = "\\u2713 Sent to Quality" + (cin.part_a_at ? " " + dm(cin.part_a_at) : "");
      sub.title = cin.part_a_by ? "Sent by " + cin.part_a_by : ""; return;
    }
    sub.className = "cb-cin-sub";
    if (!cin.can_submit) { sub.style.display = "none"; return; }
    var m = missA();
    sub.style.display = ""; sub.textContent = subWait ? "Sending\\u2026" : "Submit to Quality";
    sub.disabled = subWait || m.length > 0;
    sub.title = m.length ? "Fill first: " + m.join(", ") : "Send Part A to Quality for approval";
  }
  sub.addEventListener("click", function () { if (!sub.disabled) doSubmit(); });
  function doSubmit() {
    if (subWait || !on || !cin || cin.readonly || cin.edit_only) return;
    var stg = stageOf();
    if (stg === "a" && (cin.submitted || !cin.can_submit)) return;
    if (stg === "end" && (cin.end_sent || !endReady())) return;
    if ((stg === "b" && !cin.can_approve) || (stg === "close" && !cin.can_close)) return;
    var m = missFor(stg);
    if (m.length) { note((stg === "end" ? "Fill the red boxes first: " : "Fill first: ") + m.join(", "), true); return; }
    var vals = stg === "b" ? { acceptance: val("acceptance"), cust_intimation: val("cust_intimation"), qa_remarks: val("qa_remarks") }
             : stg === "close" ? { comments: val("comments") } : null;
    subWait = true; paintSub(); flush();
    (function go(n) {                      // the last typed entries are saved first
      var busy = inflight || Object.keys(dirty).some(function (k) { return dirty[k]; });
      if (busy && n < 50) { setTimeout(function () { go(n + 1); }, 200); return; }
      if (busy) { subWait = false; paintSub(); note("Not sent: the last entries are not saved yet", true); return; }
      subSeq++;
      try { window.parent.postMessage({ type: "cb-cin-submit", seq: subSeq, id: cin.id, stage: stg, values: vals }, "*"); } catch (x) {}
      note(stg === "b" ? "Approving\\u2026" : stg === "close" ? "Closing\\u2026" : "Sending to Quality\\u2026");
    })(0);
  }
  function status() {
    if (!cin) return "";
    var t = cin.status_text;
    if (cin.status === "A_PENDING" && cin.missing_a.length) t += " \\u2014 fill: " + cin.missing_a.join(", ");
    else if (cin.status === "QA_PENDING") t += cin.can_approve ? " \\u2014 Quality: check Part B, then press \\u2713 Approve" : "";
    else if (cin.status === "END_PENDING") t += cin.can_close ? " \\u2014 Quality: write the comments, then Approve & Close" : "";
    return t;
  }
  function flush() {
    clearTimeout(timer);
    if (inflight || !on || !cin) return;
    var ch = {}, any = false;
    Object.keys(dirty).forEach(function (k) { if (dirty[k]) { ch[k] = val(k); sentVer[k] = ver[k]; any = true; } });
    if (!any) return;
    inflight = true;
    var s = ++seq;
    waiting[s] = { id: cin.id, keys: Object.keys(ch), vers: JSON.parse(JSON.stringify(sentVer)) };
    try { window.parent.postMessage({ type: "cb-cin-save", seq: s, id: cin.id, changes: ch }, "*"); } catch (x) {}
    note("Saving\\u2026");
  }
  function edit(k, now) {
    if (!on || !cin) return;
    if (lockOf(k)) { note(lockOf(k), true); setVal(k, (cin.fields || {})[k] || ""); return; }
    if (HOLD[k] && !cin.edit_only) {               // kept on screen until Quality's button (admin edit: saved)
      held[k] = true; paint();
      note("Saved when you press " + (k === "comments" ? "Approve & Close" : "\\u2713 Approve"));
      return;
    }
    ver[k] = (ver[k] || 0) + 1; dirty[k] = true;
    if (now) flush(); else { clearTimeout(timer); timer = setTimeout(flush, 700); }
    paint();
  }
  KEYS.forEach(function (k) {
    var el = box[k];
    if (!el) return;
    if (el.tagName === "SELECT" || el.type === "checkbox") el.addEventListener("change", function () { edit(k, true); });
    else {
      el.addEventListener("input", function () { caps(el); edit(k, false); });
      el.addEventListener("blur", function () { if (dirty[k]) flush(); });
      el.addEventListener("click", function () { if (lockOf(k)) note(lockOf(k), true); });
    }
  });
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data) return;
    var d = e.data;
    if (d.type === "cb-cin-ack") {
      var w = waiting[d.seq];
      delete waiting[d.seq];
      inflight = false;
      if (!w) return;
      w.keys.forEach(function (k) { if (ver[k] === w.vers[k]) dirty[k] = false; });
      if (d.ok && d.cin && cin && d.cin.id === cin.id) cin = d.cin;
      if (!d.ok) {
        w.keys.forEach(function (k) { if (!dirty[k]) setVal(k, ((cin && cin.fields) || {})[k] || ""); });
        paint(); note("Not saved: " + (d.error || "error"), true);
      } else { paint(); var t = new Date(); note("Saved " + two(t.getHours()) + ":" + two(t.getMinutes()) + " \\u00b7 " + status()); }
      if (Object.keys(dirty).some(function (k) { return dirty[k]; })) flush();
      return;
    }
    if (d.type === "cb-cin-submit-request") { doSubmit(); return; }   // the header's button
    if (d.type === "cb-cin-submit-ack") {
      subWait = false;
      if (d.ok && d.cin && cin && d.cin.id === cin.id) {
        var was = cin.status;
        held = {}; cin = d.cin; paint();
        note(cin.status === "CLOSED" ? "Approved & closed"
             : was === "QA_PENDING" && cin.status === "OPEN" ? "Approved \\u00b7 the note is back with production for the OK / NG qty"
             : (cin.end_sent ? "Sent to Quality for closing" : "Sent to Quality") + " \\u00b7 " + status());
      }
      else { paintSub(); note("Not sent: " + (d.error || "error"), true); }
      return;
    }
    if (d.type !== "cb-data") return;
    if (d.cin && d.cin.id) {
      if (!cin || cin.id !== d.cin.id) { dirty = {}; ver = {}; sentVer = {}; held = {}; }
      on = true; cin = d.cin;
      Object.keys(held).forEach(function (k) { if (lockOf(k)) delete held[k]; });   // approved / closed meanwhile
      REQA = cin.required_a || []; REQB = cin.required_b || []; REQS = cin.required_supplier || [];
      P = cin.details_prefix || "";
      paint();
      if (!inflight) note(status());
    } else if (d.cinError) note(d.cinError, true);
    else if (d.cinLoading) note("Loading\\u2026");
  });
  window.cbPdfName = function () {
    return ["Change Information Note", cin && cin.no, cin && cin.line_name, cin && cin.date].filter(Boolean).join(" - ");
  };
})();
</script>
"""
TRACK_SCRIPT, SELECT_SCRIPT, CIN_STYLE = (s.replace("__SEL_ARROW__", SEL_ARROW).replace("__SEL_FIT__", SEL_FIT)
                                         for s in (TRACK_SCRIPT, SELECT_SCRIPT, CIN_STYLE))


def _sel(title, four=False):
    return SELECT_SCRIPT.replace("__CFG__", _json.dumps({"title": title, "four": four}))
EXTRA = {
    "track-record-sheet.html": TRACK_SCRIPT,
    "4m-change-control-sheet.html": _sel("4M Change Control Sheet", True) + FOUR_STYLE + FOUR_SCRIPT,
    "operator-status.html": _sel("Operator Status") + OPS_STYLE + OPS2_STYLE + OPS2_SCRIPT,
    "defect-recording-sheet.html": _sel("Defect Recording Sheet") + DEFECT_SCRIPT,
    "defect-recording-sheet-recliner.html": _sel("Defect Recording Sheet - Recliner") + DEFECT_SCRIPT,
    # 2026-11-14 (operator): a LINE dropdown under YEAR, as on the other sheets
    "annual-safety-chart.html": _sel("Annual Safety Chart"),
    # 2026-11-17: saved + linked (Operator sheet / 4M / Quality)
    "change-info-note.html": CIN_STYLE + CIN_SCRIPT.replace("__KEYS__", _json.dumps(CIN_KEYS)),
}
# 2026-11-12 (operator): every sheet without its own saving auto-saves what is typed / clicked
for _f in ("track-record-sheet.html", "defect-recording-sheet.html", "defect-recording-sheet-recliner.html",
           "annual-safety-chart.html", "q-chart.html", "5s-daily-check-sheet.html"):
    EXTRA[_f] = EXTRA.get(_f, "") + CELLS_SCRIPT
# 2026-11-13: the day of each box for the today-only lock
EXTRA["5s-daily-check-sheet.html"] += DATE_5S

FIVES_INFO = r"""
<style>
.cb-5s-sign{display:block;max-width:100%;max-height:26px;margin:0 auto;object-fit:contain}
.cb-5s-name{display:block;font-size:8px;line-height:1.1;text-align:center;word-break:break-all}
</style>
<script>
/* 2026-12-07 (operator): "zone me zone ka name by default … sub zone ki jagah line … line leader ka
   name, 2 leader hote hai toh dono ke name '/' ke sath … checked by me leader ke sign aayenge".
   The Control Board sends info with the saved cells (routers/control_board_cells.py fives_info):
   the header's Zone / Line / Line Leader boxes are filled from MES (read-only, never saved; a box MES
   has no value for stays as it was), and each day of CHECKED BY that has ticks shows the sign of
   that day's leader (Shift Allocation; the name when no signature is uploaded).  The boxes stay in
   place (saved entries are keyed by position). */
(function () {
  function heads() { return [].slice.call(document.querySelectorAll("#checkSheetTable .header-input")); }
  function checkedRow() {
    var rows = document.querySelectorAll("#checkSheetTable tr");
    for (var i = 0; i < rows.length; i++) {
      var c = rows[i].children[0];
      if (c && /^\s*CHECKED BY/i.test(c.textContent || "")) return rows[i];
    }
    return null;
  }
  function fill(el, v) {
    if (!el) return;
    if (v) { el.value = v; el.readOnly = true; el.setAttribute("data-cb-mes", "1"); el.title = "Filled by MES"; }
    else if (el.hasAttribute("data-cb-mes")) { el.readOnly = false; el.removeAttribute("data-cb-mes"); el.value = ""; el.title = ""; }
  }
  function signs(info) {
    var tr = checkedRow();
    if (!tr) return;
    var tds = tr.children, n = tds.length, days = (info && info.days) || {}, sg = (info && info.signs) || {};
    for (var d = 1; d <= 31; d++) {
      var td = tds[n - 31 + d - 1];
      if (!td) continue;
      var inp = td.querySelector("input"), old = td.querySelector(".cb-5s-box");
      if (old) old.remove();
      var who = days[String(d)], s = who ? sg[who] : null;
      if (s && (s.image || s.name)) {
        var box = document.createElement("span");
        box.className = "cb-5s-box";
        if (s.image) {
          var img = document.createElement("img");
          img.className = "cb-5s-sign"; img.alt = s.name || ""; img.title = s.name || ""; img.src = s.image;
          box.appendChild(img);
        } else {
          var t = document.createElement("span");
          t.className = "cb-5s-name"; t.textContent = s.name;
          box.appendChild(t);
        }
        td.appendChild(box);
        if (inp) inp.style.display = "none";
      } else if (inp) inp.style.display = "";
    }
  }
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent || d.type !== "cb-cells") return;
    var info = d.info || null, h = heads();
    if (info) {
      fill(h[0], info.zone_name || "");
      fill(h[1], info.line_name || "");
      fill(h[2], (info.leaders || []).join(" / "));
    }
    signs(info);
  });
})();
</script>
"""
EXTRA["5s-daily-check-sheet.html"] += FIVES_INFO
EXTRA["annual-safety-chart.html"] += DATE_SAFETY
EXTRA["q-chart.html"] += DATE_Q
# 2026-12-07 (operator): "q chart me by default green input rehna chahiye … holiday ke din blank … 1 dec se".
# MES sends info {q_from, q_to, q_off} with the cells (routers/control_board_cells.py q_default_info): every
# bubble of a working day from q_from to q_to (the day being filled) with nothing saved shows green; a holiday /
# off day stays blank.  Display only (data-q-def marks it); the user's click is saved as usual and then wins.
Q_DEFAULTS = r"""
<script>
(function () {
  window.cbDefaults = function (el, info, P) {
    if (!el || !el.classList || !el.classList.contains("bubble")) return;
    var dk = typeof window.cbDateOf === "function" ? String(window.cbDateOf(el, P) || "") : "";
    var on = !!(info && info.q_from && info.q_to && /^\d{4}-\d{2}-\d{2}$/.test(dk)
                && dk >= info.q_from && dk <= info.q_to && (info.q_off || []).indexOf(dk) < 0
                && el.style.display !== "none");
    var coloured = /(^|\s)bg-(green|yellow|red)(\s|$)/.test(el.className);
    if (on) {
      if (!coloured) { el.classList.add("bg-green"); el.setAttribute("data-q-def", "1"); }
    } else if (el.getAttribute("data-q-def") === "1") {
      el.classList.remove("bg-green"); el.removeAttribute("data-q-def");
    }
  };
})();
</script>
"""
EXTRA["q-chart.html"] += Q_DEFAULTS

# 2026-12-08 (operator: "Safety chart ko bhi auto fill kar de green, user change kar lega apne according, working
# calender se link kar de"): a day box with NOTHING saved shows green on the working days MES sends
# (info.s_from .. info.s_to, minus info.s_off: control_board_cells.safety_default_info — from 01-12-2026 up to the
# Safety day whose box is open).  Display only, applied before the save script's snapshot, so a default is never
# saved; a saved value (green, red or a saved blank) always wins.  A tap on a default box is the user's own change.
S_DEFAULTS = r"""
<script>
(function () {
  window.cbDefaults = function (el, info, P) {
    if (!el || !el.classList || !el.classList.contains("day-box")) return;
    var dk = typeof window.cbDateOf === "function" ? String(window.cbDateOf(el, P) || "") : "";
    var on = !!(info && info.s_from && info.s_to && /^\d{4}-\d{2}-\d{2}$/.test(dk)
                && dk >= info.s_from && dk <= info.s_to && (info.s_off || []).indexOf(dk) < 0);
    var st = el.getAttribute("data-state") || "blank";
    if (on) {
      if (st === "blank") { el.setAttribute("data-state", "green"); el.setAttribute("data-s-def", "1"); }
    } else if (el.getAttribute("data-s-def") === "1") {
      el.setAttribute("data-state", "blank"); el.removeAttribute("data-s-def");
    }
  };
  document.addEventListener("click", function (e) {
    var b = e.target && e.target.closest ? e.target.closest(".day-box[data-s-def]") : null;
    if (b) b.removeAttribute("data-s-def");
  }, true);
})();
</script>
"""
EXTRA["annual-safety-chart.html"] += S_DEFAULTS


# ── 2026-11-19 (operator): Sheet 13 — the SWCT formats ────────────────────────
# "11_swct_checksheet.html" = DAILY STANDARD WORK MONITORING CHECK SHEET (one row
# per process, a circle per day: ○ plan → ● actual → ●⁕ abnormal) and
# "9_swct.html" = STANDARD WORK DAILY CHECK SHEET (one process at a time, its
# SWCT steps with ✓ / ✗ per day).  Both get the line / month dropdowns, Save PDF
# and auto-save (CELLS_ID: marks keyed by their id, so the process-wise sheet
# keeps each process apart) with the today-only rule.
SHEET_FIXES.update({
    "std-work-monitoring-check-sheet.html": [
        ("<title>SWCT Monitoring Checksheet</title>", "<title>Standard Work Monitoring Check Sheet</title>"),
        ("<strong>SWCT MONITORING CHECKSHEET (LEGENDS FIXED)</strong>",
         "<strong>STANDARD WORK MONITORING CHECK SHEET</strong>"),
        ('<button onclick="location.reload()">Clear Data</button>', ""),
        ('<td colspan="22" class="bold title-text">YOUR COMPANY DEVICE INDIA PVT. LTD.</td>',
         '<td colspan="22" class="bold title-text"><div style="display:flex; align-items:center; gap:16px;">'
         '<div style="width:118px; flex:none; padding:3px 0;">' + LOGO_HTML + '</div>'
         '<span>TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</span></div></td>'),
        # every day cell has an id (saved by it); added process rows get circles too,
        # shown once the row has a name (SWCT_MON_SCRIPT)
        ('let html = `<tr style="height: 38px;">',
         'let html = `<tr style="height: 38px;"${proc === "" ? \' class="cb-blank"\' : ""}>'),
        ('html += `<td class="circle-cell" onclick="toggleFill(this)">',
         'html += `<td class="circle-cell" id="r${index + 1}-d${i}" onclick="toggleFill(this)">'),
        ('html += `<td></td>`;',
         'html += `<td class="circle-cell" id="r${index + 1}-d${i}" onclick="toggleFill(this)"><div class="circle-btn"></div></td>`;'),
        # the legend's three marks: plan ○ → actual ● → abnormal ●⁕ → plan (state on the cell)
        ("        .circle-btn.filled {\n            background-color: #111;\n        }",
         "        .circle-btn.filled {\n            background-color: #111;\n        }\n\n"
         "        .circle-cell[data-state=\"1\"] .circle-btn,\n"
         "        .circle-cell[data-state=\"2\"] .circle-btn {\n            background-color: #111;\n        }\n\n"
         "        .circle-cell[data-state=\"2\"] .circle-btn {\n            position: relative;\n        }\n\n"
         "        .circle-cell[data-state=\"2\"] .circle-btn::after {\n            content: \"⁕\";\n"
         "            position: absolute;\n            top: -8px;\n            right: -7px;\n"
         "            font-size: 12px;\n            line-height: 1;\n            color: #000;\n        }\n\n"
         "        tr.cb-blank:not(.cb-named) .circle-cell:not([data-state]) .circle-btn {\n            visibility: hidden;\n        }\n\n"
         "        tr.cb-blank:not(.cb-named) .circle-cell:not([data-state]) {\n            cursor: default;\n            background: transparent;\n        }"),
        ("        function toggleFill(td) {\n            const circle = td.querySelector('.circle-btn');\n"
         "            if (circle) {\n                circle.classList.toggle('filled');\n            }\n        }",
         "        // MES: plan ○ → actual ● → abnormal ●⁕ → plan (kept on the cell, so it is saved)\n"
         "        function toggleFill(td) {\n            var s = td.getAttribute('data-state') || '';\n"
         "            var n = s === '' ? '1' : (s === '1' ? '2' : '');\n"
         "            if (n) td.setAttribute('data-state', n); else td.removeAttribute('data-state');\n        }"),
    ],
    "swct-daily-check-sheet.html": [
        ("<title>DATE WISE CHECK POINTS - ALL PROCESSES</title>", "<title>Standard Work Daily Check Sheet</title>"),
        ('<button onclick="location.reload()">Clear Data</button>', ""),
        (".check-box:hover {", ".check-box.cb-x {\n            color: #d32f2f;\n        }\n\n        .check-box:hover {"),
        # the colour of a cross is a class, so a saved ✗ comes back red
        ("        function toggleCheck(el) {\n            if (el.innerHTML === '') el.innerHTML = '✓';\n"
         "            else if (el.innerHTML === '✓') {\n                el.innerHTML = '✗';\n"
         "                el.style.color = '#d32f2f'; // Red color for cross\n            } else {\n"
         "                el.innerHTML = '';\n                el.style.color = '#000';\n            }\n        }",
         "        // MES: blank → ✓ → ✗ (red) → blank\n"
         "        function toggleCheck(el) {\n            var t = el.textContent;\n"
         "            el.textContent = t === '' ? '✓' : (t === '✓' ? '✗' : '');\n"
         "            el.classList.toggle('cb-x', el.textContent === '✗');\n            el.style.color = '';\n        }"),
        # the MES wrapper of loadProcess must run on the first load too
        ("window.onload = loadProcess;", "window.onload = function () { loadProcess(); };"),
    ],
})
SWCT_MON_SCRIPT = r"""
<script>
/* MES Control Board: Standard Work Monitoring Check Sheet — an added process row
   (blank in the format) shows its day circles once it has a process name. */
(function () {
  function nameOf(tr) { return tr.querySelector("td:nth-child(2) input"); }
  function sync(tr) { var i = nameOf(tr); tr.classList.toggle("cb-named", !!(i && i.value.trim())); }
  [].forEach.call(document.querySelectorAll("tr.cb-blank"), function (tr) {
    var i = nameOf(tr);
    sync(tr);
    if (i) { i.addEventListener("input", function () { sync(tr); }); i.addEventListener("change", function () { sync(tr); }); }
  });
  document.addEventListener("click", function (e) {
    var td = e.target && e.target.closest ? e.target.closest("td.circle-cell") : null, tr = td && td.parentNode;
    if (tr && tr.classList.contains("cb-blank") && !tr.classList.contains("cb-named") && !td.hasAttribute("data-state")) {
      e.stopPropagation(); e.preventDefault();
    }
  }, true);
})();
</script>
"""
DATE_SWCT_MON = r"""
<script>
(function () {
  // day circles: tbody rows (S.NO, PROCESS, 31 days); CHECKED BY: label + 31 days;
  // VERIFIED BY: weekly boxes "Week n"
  window.cbDateOf = function (el, P) {
    if (!P.y || !P.m) return "";
    var dim = new Date(P.y, P.m, 0).getDate(), wk = /^Week (\d)$/.exec(el.placeholder || "");
    if (wk) {
      var a = 7 * (+wk[1]) - 6, b = +wk[1] === 5 ? dim : Math.min(dim, 7 * (+wk[1]));
      return a > dim ? "X" : "W:" + cbYmd(P.y, P.m, a) + ":" + cbYmd(P.y, P.m, b);
    }
    var td = el.tagName === "TD" ? el : (el.closest && el.closest("td")), tr = td && td.parentNode;
    if (!tr || !tr.parentNode) return "";
    // cells only: the format's own <script> tags sit inside some rows
    var tds = [].filter.call(tr.children, function (c) { return c.tagName === "TD"; });
    var n = tds.length, i = tds.indexOf(td), sec = tr.parentNode.tagName, d = 0;
    if (sec === "TBODY" && n === 33 && i >= 2) d = i - 1;
    else if (sec === "TFOOT" && n === 32 && i >= 1) d = i;
    if (!d) return "";
    return d <= dim ? cbYmd(P.y, P.m, d) : "X";
  };
})();
</script>
"""
SWCT_DAY_SCRIPT = r"""
<script>
/* MES Control Board: Standard Work Daily Check Sheet — one process at a time.
   Each process keeps its own entries: the rows, TOTAL, OPERATOR NAME and
   VERIFIED BY boxes get ids with the process in them (saved by id), and a
   change of process asks for the saved entries again. */
(function () {
  var orig = window.loadProcess, dd = document.getElementById("processDropdown");
  if (typeof orig !== "function" || !dd) return;
  var TOT = ["totalManual", "totalAuto", "totalWalk"], MAW = "maw";
  var tot = TOT.map(function (id) { return document.getElementById(id); });
  window.loadProcess = function () {
    if (typeof window.cbCellsFlush === "function") window.cbCellsFlush();
    tot.forEach(function (el, i) { if (el) el.id = TOT[i]; });
    orig();
    var p = dd.value;
    [].forEach.call(document.querySelectorAll("#taskTableBody tr"), function (tr, r) {
      var c = tr.children;
      for (var j = 0; j < c.length; j++) {
        if (j >= 2 && j <= 4) { var inp = c[j].querySelector("input"); if (inp) inp.id = p + "-r" + r + "-" + MAW[j - 2]; }
        else if (j >= 5) c[j].id = p + "-r" + r + "-d" + (j - 4);
      }
    });
    tot.forEach(function (el, i) { if (el) el.id = p + "-tot-" + MAW[i]; });
    var rows = document.querySelectorAll("tfoot tr");
    ["tot", "op", "vf"].forEach(function (nm, ri) {
      var tr = rows[ri];
      if (!tr) return;
      var ins = tr.querySelectorAll("input"), off = ri === 0 ? 3 : 0;
      for (var k = off; k < ins.length; k++) { ins[k].value = ""; ins[k].id = p + "-" + nm + "-d" + (k - off + 1); }
    });
    window.cbTitleExtra = dd.options[dd.selectedIndex] ? dd.options[dd.selectedIndex].text : "";
    if (typeof window.cbCellsReapply === "function") window.cbCellsReapply();
  };
})();
</script>
"""
DATE_SWCT_DAY = r"""
<script>
(function () {
  // tbody: No, description, MANUAL / AUTO / WALK, 31 days; TOTAL: label, 3 times,
  // 31 days; OPERATOR NAME / VERIFIED BY: label + 31 days
  window.cbDateOf = function (el, P) {
    if (!P.y || !P.m) return "";
    var dim = new Date(P.y, P.m, 0).getDate();
    var td = el.tagName === "TD" ? el : (el.closest && el.closest("td")), tr = td && td.parentNode;
    if (!tr || !tr.parentNode) return "";
    // cells only: the format's own <script> tags sit inside some rows
    var tds = [].filter.call(tr.children, function (c) { return c.tagName === "TD"; });
    var n = tds.length, i = tds.indexOf(td), sec = tr.parentNode.tagName, d = 0;
    if (sec === "TBODY" && i >= 5) d = i - 4;
    else if (sec === "TFOOT" && n === 35 && i >= 4) d = i - 3;
    else if (sec === "TFOOT" && n === 32 && i >= 1) d = i;
    if (!d) return "";
    return d <= dim ? cbYmd(P.y, P.m, d) : "X";
  };
})();
</script>
"""
# CELLS_SCRIPT for the SWCT sheets: a click mark with an id is keyed by it, and
# the sheet can ask for its saved entries again after rebuilding rows.
CELLS_REAPPLY = r"""  // 2026-11-19 (SWCT sheets): after a sheet rebuilds its rows (another process)
  window.cbCellsReapply = function () {
    var m = keyed();
    for (var k in m) {
      var v = read(m[k]);
      if (init && !(k in init)) init[k] = v;
      if (!(k in base)) base[k] = v;
    }
    if (scope) { apply(applied, scope); lockAll(); }
  };
  // ... and sends what was typed a moment ago before it rebuilds them
  window.cbCellsFlush = function () { clearTimeout(timer); flush(); };
"""
CELLS_ID = (CELLS_SCRIPT
            .replace('      m["k" + (k++)] = el;', '      m[el.id ? "#" + el.id : "k" + (k++)] = el;')
            .replace("  function mark(el) {", CELLS_REAPPLY + "  function mark(el) {")
            # a saved entry stays when the sheet rebuilds its rows (applied = what the sheet shows)
            .replace("if (ch) for (var k in ch) { base[k] = ch[k];", "if (ch) for (var k in ch) { base[k] = ch[k]; applied[k] = ch[k];"))
assert (CELLS_ID.count("cbCellsReapply") == 1 and CELLS_ID.count('el.id ? "#" + el.id') == 1
        and CELLS_ID.count("applied[k] = ch[k];") == 1)
EXTRA["std-work-monitoring-check-sheet.html"] = (_sel("Standard Work Monitoring Check Sheet")
                                                 + SWCT_MON_SCRIPT + CELLS_ID + DATE_SWCT_MON)
# 2026-12-25 (operator: "Jo process hai unko master se pick kar jisse operator name auto add ho jaye and verified by pe
# leader ke sign bhi auto and round rec mag welding ko single hi rakhna st#1, st#2 alg alg mat karna ... aise hi baki zone
# me bhi"): with the saved entries the Control Board sends info.swct (routers/control_board_cells.swct_daily_info) for the
# SWCT processes linked to master processes (Standard Data -> SWCT): the dropdown names them from the master ("1. Projection
# Welding + Round Rec MAG Welding"), and each day's OPERATOR NAME (Shift Allocation of the shift that checked it) and
# VERIFIED BY (that shift's line leader sign, else the name) are shown by MES.  Display only: the typed box stays under it
# (kept, never sent), and a day MES has nothing for stays as it was.  Also used by the sheets made from this format.
SWCT_DAY_INFO = r"""
<style>
.cb-sw-mes{display:flex;align-items:center;justify-content:center;gap:1px;width:100%;height:100%;min-height:30px;overflow:hidden}
.cb-sw-op{display:block;writing-mode:vertical-rl;transform:rotate(180deg);font-size:8px;line-height:1;font-weight:700;white-space:nowrap;color:#0b3d91}
.cb-sw-sign{display:block;max-width:100%;max-height:30px;margin:0 auto;object-fit:contain}
.cb-sw-lead{display:block;font-size:7px;line-height:1.05;text-align:center;word-break:break-word}
</style>
<script>
(function () {
  var dd = document.getElementById("processDropdown");
  if (!dd) return;
  var info = null, orig = {};
  [].forEach.call(dd.options, function (o) { orig[o.value] = o.text; });
  function relabel() {
    var lb = (info && info.labels) || {};
    [].forEach.call(dd.options, function (o, i) {
      var t = lb[o.value], want = t ? (i + 1) + ". " + t : orig[o.value];
      if (o.text !== want) o.text = want;
    });
    window.cbTitleExtra = dd.options[dd.selectedIndex] ? dd.options[dd.selectedIndex].text : "";
  }
  function footRow(re) {
    var rows = document.querySelectorAll("tfoot tr");
    for (var i = 0; i < rows.length; i++) {
      var c = rows[i].children[0];
      if (c && re.test(c.textContent || "")) return rows[i];
    }
    return null;
  }
  function paint() {
    var p = dd.value, days = (info && info.days && info.days[p]) || {}, sg = (info && info.signs) || {};
    [[footRow(/^\s*OPERATOR NAME/i), "op"], [footRow(/^\s*VERIFIED BY/i), "vf"]].forEach(function (x) {
      var tr = x[0];
      if (!tr) return;
      var ins = tr.querySelectorAll("input");
      for (var d = 1; d <= 31; d++) {
        var inp = ins[ins.length - 31 + d - 1];
        if (!inp) continue;
        var td = inp.parentNode, old = td.querySelector(".cb-sw-mes");
        if (old) old.remove();
        var e = days[String(d)], box = null, s;
        if (e && x[1] === "op" && e.op) {
          // the first name, written upwards (the day box is narrow); the full name(s) on hover
          box = document.createElement("span");
          String(e.op).split(" / ").forEach(function (nm) {
            var t = document.createElement("span");
            t.className = "cb-sw-op"; t.textContent = nm.split(" ")[0];
            box.appendChild(t);
          });
          box.title = e.op + " (Shift Allocation, " + e.sh + " shift)";
        } else if (e && x[1] === "vf" && e.lid && (s = sg[e.lid]) && (s.image || s.name)) {
          box = document.createElement("span");
          box.title = (s.name || "") + " (line leader, " + e.sh + " shift)";
          if (s.image) {
            var img = document.createElement("img");
            img.className = "cb-sw-sign"; img.alt = s.name || ""; img.src = s.image;
            box.appendChild(img);
          } else {
            var n = document.createElement("span");
            n.className = "cb-sw-lead"; n.textContent = s.name;
            box.appendChild(n);
          }
        }
        if (box) {
          box.className = "cb-sw-mes"; box.setAttribute("data-cb-mes", "1");
          td.appendChild(box); inp.style.display = "none";
          [].forEach.call(box.querySelectorAll(".cb-sw-op"), function (t) {      // a long name: smaller, down to 5 px
            var h = td.clientHeight - 4, fs = 8;
            while (h > 0 && fs > 5 && t.getBoundingClientRect().height > h * (td.getBoundingClientRect().height / td.clientHeight || 1)) {
              fs -= 0.5; t.style.fontSize = fs + "px";
            }
          });
        } else inp.style.display = "";
      }
    });
  }
  var prev = window.loadProcess;
  if (typeof prev === "function") {
    window.loadProcess = function () { var r = prev.apply(this, arguments); relabel(); paint(); return r; };
  }
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent || d.type !== "cb-cells") return;
    info = (d.info && d.info.swct) || null;
    relabel(); paint();
  });
})();
</script>
"""
EXTRA["swct-daily-check-sheet.html"] = (_sel("Standard Work Daily Check Sheet")
                                        + SWCT_DAY_SCRIPT + CELLS_ID + DATE_SWCT_DAY + SWCT_DAY_INFO)
# 2026-12-12 (operator: "Yeh rec zone ki SWCT hai isko rec zone me attach kar de") — the Recliner STANDARD WORK DAILY
# CHECK SHEET (operator's file, 5 processes: Round Rec, Hook Spring, Release Arm, Final, Oiling) = the Recliner variant
# of the SWCT Daily Check Sheet (ControlBoard.jsx DOCS, shown on Recliner lines only).  Same scripts as the Seat Slider
# one; its processes are rc1..rc5 (not p1..p5), so its saved marks never mix with marks made on the Seat Slider format
# (same cells doc swct-daily, per line).  The LINE box is the line dropdown, so loadProcess no longer clears it.
SHEET_FIXES["swct-daily-check-sheet-rec.html"] = [
    ("<title>SWCT Checkpoints - 5 Processes</title>", "<title>Standard Work Daily Check Sheet - Recliner</title>"),
    ('<button onclick="location.reload()">Clear Data</button>', ""),
    (".check-box:hover {", ".check-box.cb-x {\n            color: #d32f2f;\n        }\n\n        .check-box:hover {"),
    ("        function toggleCheck(el) {\n            if (el.innerHTML === '') {\n                el.innerHTML = '✓';\n"
     "                el.style.color = '#000';\n            } else if (el.innerHTML === '✓') {\n"
     "                el.innerHTML = '✗';\n                el.style.color = '#d32f2f';\n            } else {\n"
     "                el.innerHTML = '';\n                el.style.color = '#000';\n            }\n        }",
     "        // MES: blank → ✓ → ✗ (red) → blank\n"
     "        function toggleCheck(el) {\n            var t = el.textContent;\n"
     "            el.textContent = t === '' ? '✓' : (t === '✓' ? '✗' : '');\n"
     "            el.classList.toggle('cb-x', el.textContent === '✗');\n            el.style.color = '';\n        }"),
    ("            document.getElementById('lineInput').value = data.line;\n", ""),
    ("window.onload = loadProcess;", "window.onload = function () { loadProcess(); };"),
] + [(f'<option value="p{i}">', f'<option value="rc{i}">') for i in range(1, 6)] \
  + [(f"\n            p{i}: {{\n", f"\n            rc{i}: {{\n") for i in range(1, 6)]
EXTRA["swct-daily-check-sheet-rec.html"] = EXTRA["swct-daily-check-sheet.html"]
# 2026-12-12 (operator: "Rec zone me only rec ki SWCT show honi chahiye seat slider ki nahi") — the Monitoring Check Sheet
# for Recliner lines: 11_swct_checksheet_rec.html = the Seat Slider format with the 5 Recliner processes (+ 5 blank rows, so
# the typed boxes keep their positions); day circles keyed rc<row>-d<day> (not r<row>-…), apart from marks made on the
# Seat Slider rows.  Same cells doc / week boxes (swct-monitor).
SHEET_FIXES["std-work-monitoring-check-sheet-rec.html"] = [
    (a, b.replace('id="r${index + 1}-d${i}"', 'id="rc${index + 1}-d${i}"'))
    for a, b in SHEET_FIXES["std-work-monitoring-check-sheet.html"]]
EXTRA["std-work-monitoring-check-sheet-rec.html"] = EXTRA["std-work-monitoring-check-sheet.html"]


# ── 2026-11-26 (operator): "Control board ki jitni bhi sheets hai jinme weekly sign
# required hai unko section incharge ki id pe send kar de Awaiting Approval wale page me"
# — the week's sheet goes to the line's section in-charges when the week ends (Phase2/
# routers/cb_approval.py); their Approve is the weekly manager sign.  The page posts
# {type:"cb-week-signs", signs:[{week, from, to, status, name, image, at}]}: an APPROVED
# week shows the sign (the name until a signature is uploaded) in that week's box, which
# is then locked; a SENT week's empty box says "Awaiting approval" on screen only.
# Boxes: inputs with the placeholder "Week n" / "Week n Sign" (Track Record A + B, 5S,
# SWCT Monitoring, Operator), or the sheet's own window.cbWeekBoxes(week, sign) (Defect
# Recording: the 1/WEEK row's day cells of the week joined into one) or
# window.cbWeekRender(signs) (4M: one weekly box for the month).
WEEK_SIGN_SCRIPT = r"""
<style>
.cb-wsign{display:flex;align-items:center;justify-content:center;gap:3px;width:100%;box-sizing:border-box;
  overflow:hidden;padding:1px 2px;font:bold 11px/1.1 Arial,Helvetica,sans-serif;color:#0f172a;text-transform:uppercase;
  white-space:nowrap}
.cb-wsign img{max-height:100%;max-width:100%;object-fit:contain;display:block}
.cb-wwait{display:none}
.cb-wwait.cb-screen{display:block;width:100%;text-align:center;font:italic 10px Arial,Helvetica,sans-serif;color:#94a3b8;
  white-space:nowrap;overflow:hidden}
.cb-wchip{display:inline-flex;align-items:center;gap:2px;height:100%;margin:0 3px}
.cb-wchip b{font-size:9px;color:#475569}
@media print{.cb-wwait{display:none!important}}
/* 2026-12-16 (operator: "browser me jis bhi sheet par signature box hai uski jagah approve button ana chahiye, signature box
   only lan app and android apk me rahe"): in the browser a sign box is a ✓ Approve button (the MES posts approve: true; only the
   sheet's approver gets it); screen only, never printed or in the PDF (cb-screen comes off for the PDF) */
.cb-wap{display:none}
.cb-wap.cb-screen{display:inline-flex;align-items:center;justify-content:center;margin:1px auto;padding:1px 9px;border:1px solid #15803d;
  border-radius:4px;background:#16a34a;color:#fff;font:bold 10.5px/1.35 Arial,Helvetica,sans-serif;white-space:nowrap;cursor:pointer;
  text-transform:none;font-style:normal;letter-spacing:0}
.cb-wapw{display:flex;align-items:center;justify-content:center;width:100%;box-sizing:border-box;overflow:hidden;cursor:pointer}
@media print{.cb-wap{display:none!important}}
</style>
<script>
(function () {
  function dm(iso) { var m = /^(\d{4})-(\d{2})-(\d{2})T?(\d{2})?:?(\d{2})?/.exec(String(iso || "")); return m ? m[3] + "-" + m[2] + (m[4] ? " " + m[4] + ":" + m[5] : "") : ""; }
  function signEl(s, h) {
    var d = document.createElement("div");
    d.className = "cb-wsign";
    d.style.height = Math.max(14, h || 20) + "px";
    d.title = s.status === "SIGNED" ? "Signed on the sheet" + (s.at ? " · " + dm(s.at) : "")
      : "Weekly sign: " + String(s.name || "").toUpperCase() + (s.at ? " · " + dm(s.at) : "");
    if (s.image) { var im = document.createElement("img"); im.src = s.image; im.alt = s.name || ""; d.appendChild(im); }
    else d.textContent = String(s.name || "").toUpperCase();
    return d;
  }
  function waitEl(rej) {
    var w = document.createElement("div"); w.className = "cb-wwait cb-screen";
    // 2026-12-02 (operator): who rejected it, with the remark
    var by = rej && rej.by ? " by " + String(rej.by).toUpperCase() : "";
    w.textContent = rej ? "Rejected" + by + (rej.reason ? ": " + rej.reason : "") : "Awaiting approval";
    if (rej) { w.style.color = "#b91c1c"; w.style.fontWeight = "bold"; w.title = "Rejected" + by + ": " + (rej.reason || ""); }
    return w;
  }
  function clear(host) {
    [].slice.call(host.parentNode ? host.parentNode.querySelectorAll(".cb-wsign[data-cbw], .cb-wwait[data-cbw], .cb-wapw[data-cbw]") : [])
      .forEach(function (x) { if (x.getAttribute("data-cbw") === host.getAttribute("data-cbw-id")) x.parentNode.removeChild(x); });
  }
  var seq = 0;
  // 2026-12-02 (operator): sign a week box directly on the sheet (Control Board page: can_sign) —
  // a tap opens the sign box of the page; a week signed here is not sent for approval
  var canSign = false;
  var apMode = false;                 // 2026-12-16: browser — ✓ Approve instead of the sign pad (the MES decides)
  var unsign = false;                 // 2026-12-18: the admin's × on a sign (SIGN_DEL)
  function delX(d, s) { if (unsign && window.cbSignDel) window.cbSignDel(d, { slot: slotOf(s), label: wlabel(s) }); }
  function apBtn() { var b = document.createElement("span"); b.className = "cb-wap cb-screen"; b.textContent = "✓ Approve"; return b; }
  function slotOf(s) { return "w" + s.week + (s.box === "B" ? "B" : ""); }
  function wlabel(s) { return "Week " + s.week + (s.from ? " (" + dm(s.from) + " to " + dm(s.to) + ")" : "")
    + (s.box ? " · " + s.box + " shift" : ""); }
  // 2026-12-08 (operator: "jis signature box me sign karu only usi me sign hona chahiye"): a sheet with an
  // A-shift and a B-shift box per week (Track Record, Defect Recording) gets one sign PER BOX from the MES
  // (s.boxes {A, B}, s.box_signable); a box shows only its own sign, or the approver's once the week is approved
  function boxKey(el) { return el.getAttribute("data-cbw-box") || (/^B-/.test(el.id || "") ? "B" : "A"); }
  function view(s, k) {
    if (!s.boxes) return s;                                   // one box per week: as before
    var own = s.boxes[k], v = { week: s.week, from: s.from, to: s.to, box: k, reason: s.reason, by: s.by };
    if (own) { v.status = "SIGNED"; v.image = own.image; v.at = own.at; }
    else if (s.status === "APPROVED") { v.status = "APPROVED"; v.image = s.image; v.at = s.at; v.name = s.name; }
    else v.status = s.status === "SIGNED" ? "OPEN" : s.status;
    v.signable = !!(s.box_signable && s.box_signable[k]);
    return v;
  }
  function hook(el, s) {
    var on = canSign && !!s.signable;
    el.setAttribute("data-cbs-slot", on ? "w" + s.week + (s.box === "B" ? "B" : "") : "");
    el.setAttribute("data-cbs-label", on ? wlabel(s) : "");
    el.style.cursor = on ? "pointer" : "";
    if (on) el.title = (apMode ? "Tap to approve " : "Tap to sign ") + wlabel(s);
    if (el.tagName === "INPUT") {
      if (on) { el.readOnly = true; el.setAttribute("data-cbs-ro", "1"); }
      else if (el.hasAttribute("data-cbs-ro")) { el.readOnly = false; el.removeAttribute("data-cbs-ro"); }
    }
    if (!el.hasAttribute("data-cbs-click")) {
      el.setAttribute("data-cbs-click", "1");
      el.addEventListener("click", function () {
        var sl = el.getAttribute("data-cbs-slot");
        if (sl) try { window.parent.postMessage({ type: "cb-sign-open", slot: sl, label: el.getAttribute("data-cbs-label") || "" }, "*"); } catch (x) {}
      });
    }
  }
  function applyInput(el, s) {
    if (!el.getAttribute("data-cbw-id")) { el.setAttribute("data-cbw-id", "w" + (++seq)); el.setAttribute("data-cbw-ph", el.placeholder || ""); }
    var h = el.offsetHeight || (el.parentNode && el.parentNode.offsetHeight) || 20;
    clear(el);
    if (s.status === "APPROVED" || s.status === "SIGNED") {
      var d = signEl(s, h);
      d.setAttribute("data-cbw", el.getAttribute("data-cbw-id"));
      delX(d, s);
      el.style.display = "none"; el.readOnly = true; el.setAttribute("data-cb-wsigned", "1");
      el.parentNode.insertBefore(d, el.nextSibling);
    } else {
      if (el.hasAttribute("data-cb-wsigned")) { el.style.display = ""; el.removeAttribute("data-cb-wsigned"); el.readOnly = false; }
      if (el.hasAttribute("data-cb-wap")) { el.style.display = ""; el.removeAttribute("data-cb-wap"); }
      el.placeholder = s.status === "REJECTED" && !el.value ? "Rejected" + (s.by ? " by " + String(s.by).toUpperCase() : "") + (s.reason ? ": " + s.reason : "")
        : el.getAttribute("data-cbw-ph");   // 2026-11-28; 2026-12-02 by + remark
      if (canSign && s.signable && !el.value && s.status !== "REJECTED") {
        if (apMode) {                                                    // 2026-12-16: a ✓ Approve button in the box
          var w = document.createElement("div"), sl = slotOf(s), lb = wlabel(s);
          w.className = "cb-wapw"; w.style.height = Math.max(14, h || 20) + "px"; w.title = "Tap to approve " + lb;
          w.setAttribute("data-cbw", el.getAttribute("data-cbw-id"));
          w.appendChild(apBtn());
          w.addEventListener("click", function () { try { window.parent.postMessage({ type: "cb-sign-open", slot: sl, label: lb }, "*"); } catch (x) {} });
          el.style.display = "none"; el.setAttribute("data-cb-wap", "1");
          el.parentNode.insertBefore(w, el.nextSibling);
        } else el.placeholder = "✍ " + el.getAttribute("data-cbw-ph");   // 2026-12-02: no "Awaiting approval" in a sign box
      }
    }
    hook(el, s);
  }
  function applyCell(td, s) {
    if (!td.getAttribute("data-cbw-id")) td.setAttribute("data-cbw-id", "w" + (++seq));
    var h = td.offsetHeight || 24;
    [].slice.call(td.querySelectorAll(".cb-wsign, .cb-wwait, .cb-wap")).forEach(function (x) { td.removeChild(x); });
    if (s.status === "APPROVED" || s.status === "SIGNED") { var sd = signEl(s, h - 4); td.appendChild(sd); delX(sd, s); }
    else if (s.status === "REJECTED") td.appendChild(waitEl(s));         // 2026-11-28
    if (canSign && s.signable && apMode) td.appendChild(apBtn());       // 2026-12-16: browser
    else if (canSign && s.signable) {                                     // 2026-12-02
      var hw = td.querySelector(".cb-wwait");
      if (hw) hw.textContent += " · ✍ tap to sign";
      else { hw = document.createElement("div"); hw.className = "cb-wwait cb-screen"; hw.textContent = "✍ tap to sign"; td.appendChild(hw); }
    }
    hook(td, s);
  }
  function boxes(week) {
    var re = new RegExp("^Week " + week + "( Sign)?$");
    return [].filter.call(document.querySelectorAll("input"), function (el) {
      return re.test(el.getAttribute("data-cbw-ph") || el.placeholder || "");
    });
  }
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-week-signs") return;
    var signs = Array.isArray(e.data.signs) ? e.data.signs : [];
    canSign = !!e.data.can_sign; apMode = !!e.data.approve; unsign = !!e.data.unsign;
    try {
      if (typeof window.cbWeekRender === "function") { window.cbWeekRender(signs); return; }
      signs.forEach(function (s) {
        var list = typeof window.cbWeekBoxes === "function" ? window.cbWeekBoxes(s) : boxes(s.week);
        (list || []).forEach(function (el) { var v = view(s, boxKey(el)); if (el.tagName === "TD") applyCell(el, v); else applyInput(el, v); });
      });
    } catch (x) { try { console.error("week signs", x); } catch (y) {} }
  });
})();
</script>
"""
# Defect Recording: the "1/WEEK (SIGNATURE BY MANAGER)" row has a cell per day; the
# days of a week are joined into one box (once the MES posts the weeks).
# 2026-12-04 (operator): EVERY 1/WEEK row — the A-shift block AND the B-shift block (it
# used to take only the first row, so B stayed one box per day).  Both blocks show the
# same weekly sign, like the Track Record A + B week boxes (one approval per week).
DEFECT_WEEK = r"""
<script>
(function () {
  var rows = [].filter.call(document.querySelectorAll("tr"), function (tr) {
    var c = tr.firstElementChild;
    return !!(c && /^1\s*\/\s*WEEK/i.test(String(c.textContent || "").trim()));
  });
  window.cbWeekBoxes = function (s) {
    var a = +String(s.from || "").slice(8, 10), b = s.week === 5 ? 31 : +String(s.to || "").slice(8, 10);
    if (!a || !b) return [];
    var out = [];
    // 2026-12-08: the first 1/WEEK row is the A-shift block's, the second the B-shift block's (own sign each)
    rows.forEach(function (row, i) { var td = joinWeek(row, a, b); if (td) { td.setAttribute("data-cbw-box", i ? "B" : "A"); out.push(td); } });
    return out;
  };
  function joinWeek(row, a, b) {
    // cells only: the format writes the day cells with a <script> that stays inside the row
    function cells() { return [].filter.call(row.children, function (c) { return c.tagName === "TD"; }); }
    var tds = cells(), first = null;
    for (var i = 1; i < tds.length; i++) {
      var td = tds[i], d0 = +(td.getAttribute("data-cbw-day") || 0);
      if (!d0) { d0 = i; td.setAttribute("data-cbw-day", String(i)); td.setAttribute("data-cbw-span", "1"); }
    }
    tds = cells();
    tds.forEach(function (td) {
      var d0 = +(td.getAttribute("data-cbw-day") || 0);
      if (d0 === a) first = td;
    });
    if (!first) return null;
    var span = +(first.getAttribute("data-cbw-span") || 1);
    if (span < b - a + 1) {
      tds.forEach(function (td) {
        var d0 = +(td.getAttribute("data-cbw-day") || 0);
        if (d0 > a && d0 <= b && td !== first) td.parentNode.removeChild(td);
      });
      first.colSpan = b - a + 1; first.setAttribute("data-cbw-span", String(b - a + 1));
      first.style.textAlign = "center"; first.style.verticalAlign = "middle";
      if (b < 31) first.style.borderRight = "1px solid #000";
    }
    return first;
  }
})();
</script>
"""
# 4M Change Control Sheet: ONE "Weekly Check & sign" box for the month (Name + Sign):
# the approvers' names and one sign per approved week ("W1 <sign> W2 <sign>")
FOUR_WEEK = r"""
<script>
// 2026-12-02 (operator): the 'Deptt Head - Production' Sign box holds only a sign (FOUR_SIGNS below);
// the weekly approvals are no longer written into it
window.cbWeekRender = function () {};
</script>
"""
# 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the admin login gets a small red x on a sign
# that shows (the MES posts unsign: true with the signs); a tap posts {type:"cb-sign-delete", slot, label[, sm, month]}
# and the Control Board page asks, takes the delete password and deletes it (DELETE /api/cb-approval/sign).
# Screen only: never printed, never in the PDF (cb-screen comes off for the PDF).  A span, not an input or a button:
# the auto-save keys the sheet's own boxes by their place among the inputs.
SIGN_DEL = r"""
<style>
.cb-sdel{display:none}
.cb-sdel.cb-screen{display:flex;position:absolute;top:1px;right:1px;z-index:6;width:14px;height:14px;box-sizing:border-box;
  align-items:center;justify-content:center;padding:0;border:1px solid #c30010;border-radius:50%;background:#fff;color:#c30010;
  font:bold 11px/1 Arial,Helvetica,sans-serif;cursor:pointer;user-select:none}
.cb-sdel.cb-screen:hover{background:#c30010;color:#fff}
@media print{.cb-sdel{display:none!important}}
</style>
<script>
window.cbSignDel = function (host, msg) {
  if (!host) return;
  [].slice.call(host.children).forEach(function (x) { if (x.classList && x.classList.contains("cb-sdel")) host.removeChild(x); });
  if (!msg || !msg.slot) return;
  var b = document.createElement("span");
  b.className = "cb-sdel cb-screen"; b.setAttribute("role", "button"); b.setAttribute("data-delete", "icon");
  b.textContent = "\u00d7"; b.title = "Delete this sign (admin)";
  b.addEventListener("click", function (e) {
    e.preventDefault(); e.stopPropagation();
    var m = { type: "cb-sign-delete", slot: msg.slot, label: msg.label || "" };
    if (msg.sm) { m.sm = 1; m.month = msg.month; }
    try { window.parent.postMessage(m, "*"); } catch (x) { /* no MES page around the sheet */ }
  });
  try { if (window.getComputedStyle(host).position === "static") host.style.position = "relative"; } catch (x) {}
  host.appendChild(b);
};
</script>
"""
for _f in ("track-record-sheet.html", "operator-status.html", "5s-daily-check-sheet.html",
           "std-work-monitoring-check-sheet.html", "std-work-monitoring-check-sheet-rec.html"):
    EXTRA[_f] += WEEK_SIGN_SCRIPT
for _f in ("defect-recording-sheet.html", "defect-recording-sheet-recliner.html"):
    EXTRA[_f] += DEFECT_WEEK + WEEK_SIGN_SCRIPT
FOUR_SIGNS = r"""
<!-- 2026-12-02 (operator): 4M direct signs — the 'Deptt Head - Production' Sign heading and the box
     under it are ONE box holding only a sign; a row's 'Name /Sign of Manager' cell takes a sign
     (no name).  The page posts {type:"cb-direct-signs", signs:{slot:{image, at}}, can_sign,
     dept_signable, today, head_name}; a tap posts {type:"cb-sign-open", slot, label} (Control Board only).
     The Name box shows Standard Data → 4M Sheet → Production Head, centred; the block is 2 columns wider
     (taken from the empty space on its left: a 20-letter name fits) and a longer name shrinks / wraps. -->
<style>
.cb-dsign{display:flex;align-items:center;justify-content:center;width:100%;box-sizing:border-box;overflow:hidden}
.cb-dsign img{max-height:100%;max-width:100%;object-fit:contain;display:block}
.cb-dname{width:100%;box-sizing:border-box;padding:0 4px;overflow:hidden;font-weight:bold;text-align:center;
  font-family:Arial,Helvetica,sans-serif;color:#0f172a;text-transform:uppercase;line-height:1.1}
.cb-dhint{display:none}
.cb-dhint.cb-screen{display:block;text-align:center;font:italic 10px Arial,Helvetica,sans-serif;color:#94a3b8;
  white-space:nowrap;overflow:hidden}
@media print{.cb-dhint{display:none!important}}
.cb-dap{display:flex;align-items:center;justify-content:center;width:100%;height:100%}
</style>
<script>
(function () {
  var st = { signs: {}, can: false, dept: false, today: "", head: "", ap: false, unsign: false }, rowsByKey = {};
  function delX(p, slot, label) { if (st.unsign && window.cbSignDel) window.cbSignDel(p, { slot: slot, label: label }); }  // 2026-12-18
  // 2026-12-16: browser — a ✓ Approve button (cb-wap: WEEK_SIGN_SCRIPT's style) instead of the sign pad
  function apBtn() { var b = document.createElement("span"); b.className = "cb-wap cb-screen"; b.textContent = "✓ Approve"; return b; }
  function openSign(slot, label) {
    try { window.parent.postMessage({ type: "cb-sign-open", slot: slot, label: label }, "*"); } catch (x) {}
  }
  function pic(src, h) {
    var d = document.createElement("div"); d.className = "cb-dsign"; d.style.height = h + "px";
    var im = document.createElement("img"); im.src = src; im.alt = "sign"; d.appendChild(im); return d;
  }
  function hint(t) { var d = document.createElement("div"); d.className = "cb-dhint cb-screen"; d.textContent = t; return d; }
  function wipe(td) { [].slice.call(td.querySelectorAll(".cb-dsign, .cb-dhint, .cb-wap, .cb-dap")).forEach(function (x) { x.parentNode.removeChild(x); }); }
  function clickOnce(el, fn) {
    if (el.hasAttribute("data-cbs-click")) return;
    el.setAttribute("data-cbs-click", "1"); el.addEventListener("click", fn);
  }
  // the 'Deptt Head - Production' block: its Sign heading and the box under it become one box
  function deptBox() {
    var head = null;
    [].some.call(document.querySelectorAll("td"), function (td) {
      if (String(td.textContent || "").trim() === "Deptt Head - Production") { head = td; return true; }
      return false;
    });
    if (!head) return null;
    var tr = head.parentNode, sign = tr.cells[tr.cells.length - 1];
    if (!sign || String(sign.textContent || "").trim().indexOf("Sign") !== 0) return null;
    if (!sign.hasAttribute("data-cbs-merged")) {
      var next = tr.nextElementSibling, last = next && next.cells[next.cells.length - 1];
      if (last && last.querySelector("input") && last.colSpan === sign.colSpan) last.parentNode.removeChild(last);
      sign.rowSpan = 2; sign.style.verticalAlign = "top"; sign.setAttribute("data-cbs-merged", "1");
    }
    if (!tr.hasAttribute("data-cbs-wide")) {             // a wider Name box: the whole name shows
      var lbl = nameLabel(tr), gap1 = head.previousElementSibling;
      var gap2 = lbl && lbl.previousElementSibling, val = lbl && lbl.nextElementSibling;
      if (gap1 && gap2 && val && gap1.colSpan === 19 && gap2.colSpan === 19 && head.colSpan === 3 && val.colSpan === 2) {
        gap1.colSpan = 17; head.colSpan = 5; gap2.colSpan = 17; val.colSpan = 4;   // 2026-12-02: 20 letters fit
      }
      tr.setAttribute("data-cbs-wide", "1");
    }
    return sign;
  }
  function nameLabel(tr) {
    var next = tr && tr.nextElementSibling, lbl = null;
    if (next) [].some.call(next.cells, function (c) {
      if (String(c.textContent || "").trim() === "Name") { lbl = c; return true; } return false; });
    return lbl;
  }
  // Standard Data → 4M Sheet → Production Head, in the Name box (fitted, never cut off)
  function paintHead() {
    var sign = deptBox(); if (!sign) return;
    var lbl = nameLabel(sign.parentNode), td = lbl && lbl.nextElementSibling;
    if (!td) return;
    var inp = td.querySelector("input"), old = td.querySelector(".cb-dname");
    if (old) old.parentNode.removeChild(old);
    var name = String(st.head || "").trim();
    if (!name) { if (inp) inp.style.display = ""; return; }
    if (inp) inp.style.display = "none";
    var d = document.createElement("div"); d.className = "cb-dname"; d.textContent = name; d.title = name;
    td.appendChild(d);
    var fs = 12; d.style.fontSize = fs + "px"; d.style.whiteSpace = "nowrap";
    while (d.scrollWidth > d.clientWidth + 1 && fs > 7.5) { fs -= 0.5; d.style.fontSize = fs + "px"; }
    if (d.scrollWidth > d.clientWidth + 1) d.style.whiteSpace = "normal";   // still too long: two lines
  }
  function paintDept() {
    var td = deptBox();
    if (!td) return;
    wipe(td);
    var s = st.signs.dept, h = Math.max(20, (td.offsetHeight || 48) - 18);
    if (s && s.image) {
      var pd = pic(s.image, h); td.appendChild(pd); delX(pd, "dept", "Deptt Head - Production"); td.title = "Signed on the sheet";
      td.setAttribute("data-cbs-slot", ""); td.style.cursor = "";
      return;
    }
    var on = st.can && st.dept;
    td.setAttribute("data-cbs-slot", on ? "dept" : ""); td.style.cursor = on ? "pointer" : "";
    td.title = on ? (st.ap ? "Tap to approve" : "Tap to sign") : "";
    if (on && st.ap) {                                                   // 2026-12-16: under the 'Sign' heading
      var w = document.createElement("div"); w.className = "cb-dap"; w.style.height = "auto"; w.style.paddingTop = "6px";
      w.appendChild(apBtn()); td.appendChild(w);
    } else if (on) td.appendChild(hint("✍ tap to sign"));
    clickOnce(td, function () { if (td.getAttribute("data-cbs-slot")) openSign("dept", "Deptt Head - Production"); });
  }
  // a 4M row's 'Name /Sign of Manager' cell: a sign, no name
  window.cbRowSign = function (row) {
    if (!row || !row.d || !row.tr || !row.d.key) return;
    rowsByKey[row.d.key] = row;
    var td = row.tr.cells[12];
    if (!td) return;
    var ta = td.querySelector("textarea"), slot = "m:" + row.d.key, s = st.signs[slot];
    wipe(td);
    if (s && s.image) {
      if (ta) ta.style.display = "none";
      var pr = pic(s.image, Math.max(18, (td.offsetHeight || 30) - 4)); td.appendChild(pr);
      delX(pr, slot, "Name / Sign of Manager · " + (row.d.label || ""));
      td.title = "Signed on the sheet"; td.setAttribute("data-cbs-slot", ""); td.style.cursor = "";
      return;
    }
    if (ta) ta.style.display = "";
    var on = st.can && !!st.today && String(row.d.date || "") <= st.today;
    td.setAttribute("data-cbs-slot", on ? slot : ""); td.style.cursor = on ? "pointer" : "";
    if (on) {
      td.title = st.ap ? "Tap to approve" : "Tap to sign";
      if (ta) { ta.readOnly = true; ta.tabIndex = -1; if (!ta.value) ta.placeholder = st.ap ? "" : "✍"; }
      if (st.ap && !(ta && ta.value)) {                                  // 2026-12-16: the button in the cell
        if (ta) ta.style.display = "none";
        var w = document.createElement("div"); w.className = "cb-dap"; w.style.minHeight = Math.max(18, (td.offsetHeight || 24) - 4) + "px";
        w.appendChild(apBtn()); td.appendChild(w);
      }
    }
    clickOnce(td, function () {
      var sl = td.getAttribute("data-cbs-slot");
      if (sl) openSign(sl, "Name / Sign of Manager · " + (row.d.label || ""));
    });
  };
  function paintRows() {
    Object.keys(rowsByKey).forEach(function (k) {
      var r = rowsByKey[k];
      if (r.tr && document.body.contains(r.tr)) window.cbRowSign(r); else delete rowsByKey[k];
    });
  }
  window.addEventListener("message", function (e) {
    if (e.source !== window.parent || !e.data || e.data.type !== "cb-direct-signs") return;
    st.signs = e.data.signs || {}; st.can = !!e.data.can_sign; st.dept = !!e.data.dept_signable; st.ap = !!e.data.approve;
    st.unsign = !!e.data.unsign;
    st.today = String(e.data.today || ""); st.head = String(e.data.head_name || "");
    try { paintDept(); paintHead(); paintRows(); } catch (x) { try { console.error("direct signs", x); } catch (y) {} }
  });
  // one box from the start (also printed / opened without the MES)
  function early() { try { deptBox(); } catch (x) {} }
  early(); setTimeout(early, 300); setTimeout(early, 1500);
})();
</script>
"""
EXTRA["4m-change-control-sheet.html"] += FOUR_WEEK + WEEK_SIGN_SCRIPT + FOUR_SIGNS   # 2026-12-02


# ── 2026-12-11 (operator: "is file ko control board ke skill Matrix me upload kar de") ──────────────────
# Skill Matrix = OPERATOR SKILL MATRIX (FLEXIBILITY CHART), one sheet per line per financial year (APR-MAR).
# Auto-saved like the other sheets (CELLS_SCRIPT, doc "skill-matrix", period = the page date's financial year,
# line = the sheet's DEPT/ LINE dropdown).  Operator: the line leader may UPDATE any box during the year
# (skill levels are upgraded) - no "earlier day" lock for this sheet (control_board_cells.FREE_EDIT_DOCS).
# Skill circles keep their level in data-state (saved as a click mark); the operator photo is shrunk to
# 112 x 128 px JPEG (~6-9 KB) and saved in a hidden box of its cell.  SM_PHOTO = False: no photo upload.
SM_PHOTO = True
_SM_LOGO = LOGO_HTML.replace("height:44px", "height:34px")
SHEET_FIXES["skill-matrix.html"] = [
    # no bulk clear (earlier entries stay; every change is logged)
    ('<button onclick="location.reload()">Clear Data</button>', ""),
    ('<input type="text" class="inp inp-left inp-bold" value="2025/2026" style="width:120px;">',
     '<input type="text" class="inp inp-left inp-bold" id="sm-year" value="2025/2026" style="width:120px;">'),
    # the logo gets the S.NO + OPERATOR NAME columns (the S.NO column alone is 42 px)
    ('<td colspan="29" class="company-title">', '<td colspan="28" class="company-title">'),
    # Save PDF draws an <svg> from its own markup: the circles need their size there, not only in the CSS
    ('<svg class="${cls}" viewBox="0 0 32 32">',
     '<svg class="${cls}" viewBox="0 0 32 32" width="${cls === "guide-svg" ? 20 : 30}" height="${cls === "guide-svg" ? 20 : 30}">'),
    ('<td colspan="29" class="sheet-title">', '<td colspan="28" class="sheet-title">'),
    ('<span class="photo-placeholder">+ Photo</span>',
     '<span class="photo-placeholder">+ Photo</span><input type="text" class="sm-photo" style="display:none">'
     if SM_PHOTO else ""),
]
if not SM_PHOTO:
    SHEET_FIXES["skill-matrix.html"].append(('onclick="pickPhoto(this)"', ""))
SHEET_RE_FIXES = {
    "skill-matrix.html": [
        # 2026-12-21 (operator): the A / I lines under LEGENDS:- (NATURE OF PROCESS) in red
        (r'A --- MARU-A PROCESS<br>\s*I &nbsp;--- INSPECTION PROCESS',
         '<span class="sm-legred">A --- MARU-A PROCESS</span><br>\n                        '
         '<span class="sm-legred">I &nbsp;--- INSPECTION PROCESS</span>'),
        (r'<td rowspan="2" style="padding: 2px;">\s*<svg viewBox="0 0 80 46"[\s\S]*?</svg>\s*</td>',
         '<td rowspan="2" colspan="2" style="padding: 2px;">' + _SM_LOGO + '</td>'),
        (r'function cycleSkill\(td\) \{[\s\S]*?td\.innerHTML = getSkillSVG\(lvl\);\s*\}',
         'function cycleSkill(td) {\n'
         '            // MES: the level is kept in data-state (saved by the Control Board)\n'
         '            let s = td.getAttribute("data-state");\n'
         '            let lvl = parseInt(s != null ? s : (td.getAttribute("data-level") || "0"), 10);\n'
         '            lvl = ((lvl >= 0 && lvl <= 4 ? lvl : 0) + 1) % 5;\n'
         '            td.setAttribute("data-level", lvl);\n'
         '            td.setAttribute("data-state", String(lvl));\n'
         '            td.innerHTML = getSkillSVG(lvl);\n'
         '        }'),
        (r'uploader\.addEventListener\("change", function \(e\) \{[\s\S]*?reader\.readAsDataURL\(file\);\s*\}\);',
         'uploader.addEventListener("change", function (e) {\n'
         '            const file = e.target.files[0];\n'
         '            if (!file || !activePhotoCell) return;\n'
         '            if (window.smPhoto) window.smPhoto(file, activePhotoCell);   // MES: cropped, shrunk + saved\n'
         '            e.target.value = "";                                          // MES: the same file may be picked again\n'
         '        });'),
    ],
}
SM_SCRIPT = r"""
<script>
/* MES Control Board - Skill Matrix (2026-12-11). */
(function () {
  // vertical text (process names, PLAN / ACTUAL) is drawn as SVG text turned -90 deg: same look on screen, and
  // Save PDF draws an <svg> exactly (it cannot draw writing-mode or turned HTML text).  A process name is typed in
  // the sheet's own editable box, shown only while typing (click the cell).
  var vs = document.createElement("style");
  vs.textContent = "td.sm-vcell{position:relative}td.sm-vcell.v-proc-cell{cursor:text}" +
    // transparent, not hidden: the auto-save reads the box's innerText, which is empty for hidden text
    "td.sm-vcell:not(.sm-edit)>.v-proc,td.sm-vcell>.v-text{color:transparent}" +
    "td.sm-vcell.sm-edit>svg.sm-vsvg{display:none}" +
    // Save PDF places an <svg> centred by margin:auto off its box: centre the circles as inline content
    ".skill-svg,.guide-svg{display:inline-block!important;margin:0!important;vertical-align:middle}" +
    ".skill-cell,td[id^=guideIcon]{text-align:center;line-height:0}";
  document.head.appendChild(vs);
  var FS = 10.5, LH = 12, mc = document.createElement("canvas").getContext("2d");
  mc.font = "bold 10.5px Calibri, Carlito, Arial, sans-serif";
  function esc(t) { return String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  function wrap(t, max) {
    var out = [];
    String(t || "").split(/\n/).forEach(function (para) {
      var cur = "";
      para.split(/\s+/).filter(Boolean).forEach(function (w) {
        var x = cur ? cur + " " + w : w;
        if (cur && mc.measureText(x).width > max) { out.push(cur); cur = w; } else cur = x;
      });
      if (cur) out.push(cur);
    });
    return out;
  }
  function vdraw(td, text) {
    var old = td.querySelector("svg.sm-vsvg");
    if (old) old.parentNode.removeChild(old);
    var w = td.clientWidth, h = td.clientHeight, lines = wrap(text, h - 8);
    var ts = lines.map(function (l, i) {
      return '<tspan x="0" y="' + ((i - (lines.length - 1) / 2) * LH + FS * 0.35).toFixed(1) + '">' + esc(l) + "</tspan>";
    }).join("");
    td.insertAdjacentHTML("beforeend", '<svg class="sm-vsvg" xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h +
      '" viewBox="0 0 ' + w + " " + h + '" style="position:absolute;left:0;top:0;pointer-events:none">' +
      '<g transform="translate(' + (w / 2) + "," + (h / 2) + ') rotate(-90)"><text text-anchor="middle" ' +
      'font-family="Calibri, Carlito, Arial, sans-serif" font-weight="700" font-size="' + FS + '" fill="#000">' + ts + "</text></g></svg>");
  }
  // 2026-12-12: redrawn when the cell changes size (process blocks after the last process are taken out)
  function onSize(td, fn) { try { new ResizeObserver(fn).observe(td); } catch (x) { /* old browser: drawn once */ } }
  [].forEach.call(document.querySelectorAll(".v-text"), function (d) {
    var td = d.parentNode, t = d.textContent.trim();
    td.classList.add("sm-vcell"); vdraw(td, t);
    onSize(td, function () { vdraw(td, t); });
  });
  [].forEach.call(document.querySelectorAll(".v-proc"), function (d) {
    var td = d.parentNode;
    td.classList.add("sm-vcell");
    var redraw = function () { if (!td.classList.contains("sm-edit")) vdraw(td, d.innerText.trim()); };
    redraw();
    new MutationObserver(redraw).observe(d, { childList: true, characterData: true, subtree: true });   // saved text put back
    onSize(td, redraw);
    // edit mode follows the box's own focus (a locked box never takes focus: stays as drawn)
    td.addEventListener("click", function () { if (d.isContentEditable && document.activeElement !== d) d.focus(); });
    d.addEventListener("focus", function () { if (d.isContentEditable) td.classList.add("sm-edit"); });
    d.addEventListener("blur", function () { td.classList.remove("sm-edit"); redraw(); });
  });

  // skill circles: drawn from data-state (the saved level); no state = the sheet's own default
  var cells = document.querySelectorAll(".skill-cell");
  [].forEach.call(cells, function (td) { td.setAttribute("data-def", td.getAttribute("data-level") || "0"); });
  function lvl(td) {
    var s = td.getAttribute("data-state"), n = parseInt(s != null ? s : td.getAttribute("data-def"), 10);
    return n >= 0 && n <= 4 ? n : 0;
  }
  new MutationObserver(function (ms) {
    ms.forEach(function (m) {
      var td = m.target, n = lvl(td);
      if (!td.classList || !td.classList.contains("skill-cell")) return;
      if (String(n) === td.getAttribute("data-level") && td.firstElementChild) return;
      td.setAttribute("data-level", String(n));
      td.innerHTML = getSkillSVG(n);
    });
  }).observe(document.body, { attributes: true, attributeFilter: ["data-state"], subtree: true });

  // operator photo: kept (JPEG data) in the hidden box of its cell, which the auto-save saves
  var MAXLEN = 15000;
  function draw(td) {
    var inp = td && td.querySelector("input.sm-photo");
    if (!inp) return;
    var v = String(inp.value || ""), img = td.querySelector("img.photo-preview");
    if (img && img.getAttribute("src") === v) return;
    [].slice.call(td.childNodes).forEach(function (n) { if (n !== inp) td.removeChild(n); });
    if (/^data:image\/jpeg;base64,/.test(v)) {
      img = document.createElement("img");
      img.className = "photo-preview"; img.alt = "Photo"; img.src = v;
      td.insertBefore(img, inp);
    } else {
      var sp = document.createElement("span");
      sp.className = "photo-placeholder"; sp.textContent = "+ Photo";
      td.insertBefore(sp, inp);
    }
  }
  document.addEventListener("input", function (e) {
    var t = e.target;
    if (t && t.classList && t.classList.contains("sm-photo")) draw(t.closest("td"));
  });
  // 2026-12-14 (operator: "jab operator photo upload hoti hai toh crop ka option bhi de de"): the picked picture opens a
  // crop box first, in the photo's own shape (112 x 128): drag to move; zoom with the slider, - / + or the mouse wheel,
  // two fingers on a phone; "Use photo" saves what is inside the frame, "Cancel" saves nothing.
  var ccs = document.createElement("style");
  ccs.textContent = ".sm-crop{padding:4px 14px 6px;text-align:center}.sm-crop canvas{width:280px;height:320px;max-width:100%;" +
    "border:1px solid #cbd5e1;border-radius:6px;touch-action:none;cursor:grab;background:#f8fafc}" +
    ".sm-crop-z{display:flex;align-items:center;gap:8px;margin:8px auto 0;max-width:280px}.sm-crop-z input{flex:1}" +
    ".sm-crop-z button{width:38px;height:34px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;font-size:18px;" +
    "font-weight:700;cursor:pointer;color:#0f172a}.sm-pick-ft button.sm-ok{background:#1d4ed8;border-color:#1d4ed8;color:#fff}";
  document.head.appendChild(ccs);
  function crop(im, done) {
    var CW = 280, CH = 320, ov = document.createElement("div");
    ov.className = "sm-pick no-print cb-tip";
    var zz = parseFloat(document.documentElement.style.zoom) || 1;
    if (zz !== 1) ov.style.zoom = String(1 / zz);
    ov.innerHTML = '<div class="sm-pick-box" role="dialog" style="width:330px"><div class="sm-pick-hd">Crop photo' +
      '<small>Drag the picture to move it; zoom with the slider</small></div><div class="sm-crop"><canvas width="' + CW +
      '" height="' + CH + '"></canvas><div class="sm-crop-z"><button type="button" data-z="-1" aria-label="Zoom out">&minus;</button>' +
      '<input type="range" min="100" max="500" step="1" value="100" aria-label="Zoom"><button type="button" data-z="1"' +
      ' aria-label="Zoom in">+</button></div></div><div class="sm-pick-ft"><button type="button" class="sm-x">Cancel</button>' +
      '<button type="button" class="sm-ok">Use photo</button></div></div>';
    var cv = ov.querySelector("canvas"), g = cv.getContext("2d"), rg = ov.querySelector("input[type=range]");
    var fit = Math.max(CW / im.width, CH / im.height), sc = fit;
    var x = (CW - im.width * sc) / 2, y = (CH - im.height * sc) / 2;
    function clamp() {
      x = Math.min(0, Math.max(CW - im.width * sc, x));
      y = Math.min(0, Math.max(CH - im.height * sc, y));
    }
    function paint() {
      g.fillStyle = "#fff"; g.fillRect(0, 0, CW, CH);
      g.drawImage(im, x, y, im.width * sc, im.height * sc);
    }
    function zoomTo(pct, cx, cy) {
      pct = Math.max(100, Math.min(500, pct));
      var ns = fit * pct / 100;
      if (cx == null) { cx = CW / 2; cy = CH / 2; }
      x = cx - (cx - x) * ns / sc; y = cy - (cy - y) * ns / sc; sc = ns;
      rg.value = String(Math.round(pct));
      clamp(); paint();
    }
    function px(e) {                          // a pointer position in canvas pixels (any page zoom)
      var r = cv.getBoundingClientRect();
      return [(e.clientX - r.left) * CW / r.width, (e.clientY - r.top) * CH / r.height];
    }
    var pts = {}, pinch = 0;
    function dist() { var a = Object.keys(pts).map(function (k) { return pts[k]; }); return Math.hypot(a[0][0] - a[1][0], a[0][1] - a[1][1]); }
    cv.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      try { cv.setPointerCapture(e.pointerId); } catch (x0) { /* old browser */ }
      pts[e.pointerId] = px(e);
      if (Object.keys(pts).length === 2) pinch = dist();
    });
    cv.addEventListener("pointermove", function (e) {
      if (!pts[e.pointerId]) return;
      var p = px(e), o = pts[e.pointerId], n = Object.keys(pts).length;
      pts[e.pointerId] = p;
      if (n === 1) { x += p[0] - o[0]; y += p[1] - o[1]; clamp(); paint(); }
      else if (n === 2 && pinch) {
        var d = dist(), a = Object.keys(pts).map(function (k) { return pts[k]; });
        zoomTo(sc / fit * 100 * d / pinch, (a[0][0] + a[1][0]) / 2, (a[0][1] + a[1][1]) / 2);
        pinch = d;
      }
    });
    function up(e) { delete pts[e.pointerId]; pinch = 0; }
    cv.addEventListener("pointerup", up); cv.addEventListener("pointercancel", up);
    cv.addEventListener("wheel", function (e) {
      e.preventDefault();
      var p = px(e);
      zoomTo(sc / fit * 100 * (e.deltaY < 0 ? 1.1 : 1 / 1.1), p[0], p[1]);
    }, { passive: false });
    rg.addEventListener("input", function () { zoomTo(+rg.value); });
    [].forEach.call(ov.querySelectorAll("button[data-z]"), function (b) {
      b.addEventListener("click", function () { zoomTo(sc / fit * 100 + 25 * +b.getAttribute("data-z")); });
    });
    function close() { if (ov.parentNode) ov.parentNode.removeChild(ov); document.removeEventListener("keydown", key, true); }
    function key(e) { if (e.key === "Escape") close(); }
    document.addEventListener("keydown", key, true);
    ov.querySelector(".sm-x").addEventListener("click", close);
    ov.addEventListener("click", function (e) { if (e.target === ov) close(); });
    ov.querySelector(".sm-ok").addEventListener("click", function () {
      var W = 112, H = 128, c = document.createElement("canvas"), g2 = c.getContext("2d"), k = W / CW;
      c.width = W; c.height = H;
      g2.fillStyle = "#fff"; g2.fillRect(0, 0, W, H);
      g2.drawImage(im, x * k, y * k, im.width * sc * k, im.height * sc * k);
      close();
      done(c);
    });
    paint();
    document.body.appendChild(ov);
  }
  window.smPhoto = function (file, td) {
    var inp = td.querySelector("input.sm-photo");
    if (!inp || inp.readOnly) return;
    var fr = new FileReader();
    fr.onload = function () {
      var im = new Image();
      im.onload = function () { crop(im, function (c) {
        var q = 0.8, url = c.toDataURL("image/jpeg", q);
        while (url.length > MAXLEN && q > 0.35) { q -= 0.1; url = c.toDataURL("image/jpeg", q); }
        if (url.length > MAXLEN) { alert("This photo could not be made small enough."); return; }
        if (inp.readOnly) return;               // locked while the crop box was open
        inp.value = url;
        inp.dispatchEvent(new Event("input", { bubbles: true }));
      }); };
      im.onerror = function () { alert("This file is not a picture."); };
      im.src = fr.result;
    };
    fr.readAsDataURL(file);
  };

  // YEAR = the financial year of the Control Board's date (read-only once the Control Board sends it)
  var yr = document.getElementById("sm-year");
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent || d.type !== "cb-cells" || !yr) return;
    var m = /^(\d{4})-\d{2}$/.exec(String(d.period || ""));
    if (m) { yr.value = m[1] + "/" + (+m[1] + 1); yr.readOnly = true; }
  });
})();
</script>
"""
# the DEPT/ LINE box is the line dropdown (SELECT_SCRIPT finds a "LINE:" label; this sheet's says "DEPT/ LINE:")
_SM_SEL = _sel("Skill Matrix")
assert _SM_SEL.count("field(/^LINE( NAME)? ?:-?$/)") == 1
_SM_SEL = _SM_SEL.replace("field(/^LINE( NAME)? ?:-?$/)", "field(/^(DEPT ?\\/ ?)?LINE( NAME)? ?:-?$/)")
# 2026-12-16 (operator: "loop Pipe zone me skill matrix teeno lines ki common hai toh line name me teeno line ka name aana
# chahiye"; chose one sheet for all three): the lines of a shared zone are ONE entry of the DEPT/ LINE dropdown, named with
# all of them ("LOOP_PIPE_1 / LOOP_PIPE_2 / LOOP_PIPE_3"); its value is the line picked on the page (else the zone's first
# in the list).  MES keeps the sheet on the zone's first line (control_board_cells.SM_SHARED_ZONES — the same zones).
# 2026-12-23 (operator: "dept/line me slider and recliner zone me baki sabhi line ka name bhi show hona chahiye yra ko
# chhodkar … sabse pahle usi line ka name rahe jis line ki wo skill matrix hai"): MES posts smx.names (control_board_cells
# sm_line_names: the line, then the zone's other lines, no YRA line; a YRA line only itself) — the picked line's entry
# shows them all; the other entries of the dropdown keep their own name so the list stays easy to pick from.
SM_SHARE_JS = r"""  var SM_SHARE = ["LOOP_PIPE"], SMX = null;
  function smShare(lines, keep) {
    var out = [], at = {};
    lines.forEach(function (l) {
      var z = String(l.zone_name || "").toUpperCase();
      if (SMX && SMX.names && SMX.names.length > 1 && String(SMX.line_id) === String(l.line_id)) {
        out.push({ zone_name: l.zone_name, line_name: SMX.names.join(" / "), line_id: l.line_id }); return;
      }
      if (SM_SHARE.indexOf(z) < 0) { out.push(l); return; }
      if (at[z] == null) { at[z] = out.length; out.push({ zone_name: l.zone_name, names: [], ids: [] }); }
      out[at[z]].names.push(String(l.line_name || "")); out[at[z]].ids.push(String(l.line_id));
    });
    return out.map(function (g) {
      if (!g.ids) return g;
      var nm = g.names.slice().sort(function (a, b) { return a.localeCompare(b, undefined, { numeric: true }); });
      return { zone_name: g.zone_name, line_name: nm.join(" / "), line_id: g.ids.indexOf(String(keep)) >= 0 ? keep : g.ids[0] };
    });
  }
  function buildLine(lines, pick) {"""
_old_bl = """  function buildLine(lines, pick) {"""
_old_fe = """    var html = '<option value="">Select line</option>';
    lines.forEach(function (l) {"""
assert _SM_SEL.count(_old_bl) == 1 and _SM_SEL.count(_old_fe) == 1
_SM_SEL = _SM_SEL.replace(_old_bl, SM_SHARE_JS).replace(_old_fe, _old_fe.replace("lines.forEach", "smShare(lines, keep).forEach"))
_old_call = "    buildLine(Array.isArray(e.data.lines) ? e.data.lines : [], e.data.line_id);\n"
assert _SM_SEL.count(_old_call) == 1
_SM_SEL = _SM_SEL.replace(_old_call, "    SMX = e.data.smx || null;\n" + _old_call)
# 2026-12-12 (operator: "skill Matrix … data fetch karne ka option … process name machine master se … ek process ke liye
# 2 column … operator name employee master se aayenge jab user tap kare toh list open ho") — the Control Board sends the
# line's stations ("sm" in cb-data: blocks = 6 x [first machine, second machine], from Machine Master processes grouped
# by Shift Allocation's linked processes) and the Employee Master operators.  Process names: filled once by themselves
# when all 12 boxes are empty (current financial year, editable), and by the "Fetch process names" button any time.
# Operator name: a tap opens the operator list (this line's zone first, search, all zones).  Everything here lives in
# .toolbar / .no-print, which the auto-save never numbers or saves; the boxes it fills are saved as if typed.
SM_FETCH = r"""
<script>
/* MES Control Board - Skill Matrix: process names and operators from MES (2026-12-12). */
(function () {
  var sm = null, cellsAt = null, done = {};
  function procs() { return [].slice.call(document.querySelectorAll(".v-proc")); }
  function names() { return [].slice.call(document.querySelectorAll("tr.op-row input.inp-left")); }
  function fyOf(iso) {
    var y = +String(iso || "").slice(0, 4), m = +String(iso || "").slice(5, 7);
    if (!y || !m) return "";
    var a = m >= 4 ? y : y - 1, b = (a + 1) % 100;
    return a + "-" + (b < 10 ? "0" : "") + b;
  }
  function locked(el) { return el.hasAttribute("data-cb-lock") || el.getAttribute("contenteditable") === "false" || !!el.readOnly; }
  // 2026-12-12: PROCESS NUMBER / NATURE OF PROCESS / MIN. DESIRED SKILL LEVEL of each block, from Standard Data -> Skill Matrix
  function rowInputs(re) {
    var tr = [].filter.call(document.querySelectorAll("table tr"), function (t) { return re.test(t.textContent); })[0];
    return tr ? [].slice.call(tr.querySelectorAll("input.inp")).slice(0, 6) : [];
  }
  var numInp = rowInputs(/PROCESS NUMBER/), natInp = rowInputs(/NATURE OF PROCESS/);
  var minTd = [].slice.call(document.querySelectorAll("thead .skill-cell")).slice(0, 6);
  function setVal(inp, v) {
    inp.value = v;
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function lvlOf(td) {
    var s = td.getAttribute("data-state"), n = parseInt(s != null ? s : (td.getAttribute("data-def") || td.getAttribute("data-level")), 10);
    return n >= 0 && n <= 4 ? n : 0;
  }
  function fillExtras(onlyEmpty) {                  // only where Standard Data has a value
    var n = 0;
    for (var b = 0; b < 6; b++) {
      var no = sm.nums && sm.nums[b], na = sm.natures && sm.natures[b], mi = sm.mins && sm.mins[b];
      var a = numInp[b], c = natInp[b], t = minTd[b];
      if (no && a && !locked(a) && a.value !== no && !(onlyEmpty && a.value.trim())) { setVal(a, no); n++; }
      if (na && c && !locked(c) && c.value !== na && !(onlyEmpty && c.value.trim())) { setVal(c, na); n++; }
      if (mi && t && !t.hasAttribute("data-cb-lock") && !(onlyEmpty && t.hasAttribute("data-state"))) {
        var k = (mi - lvlOf(t) + 5) % 5;            // the circle steps one level per tap: the auto-save saves it as a tap
        if (k) { for (var i = 0; i < k; i++) t.click(); n++; }
      }
    }
    return n;
  }
  function lineOfScope() { return cellsAt ? String(cellsAt.scope || "").split("|")[1] || "" : ""; }
  function ready() { return !!(sm && sm.blocks && cellsAt && cellsAt.canSave && lineOfScope() === String(sm.line_id)); }
  function fill() {
    var n = 0;
    procs().forEach(function (el, i) {
      var b = sm.blocks[Math.floor(i / 2)] || ["", ""], v = b[i % 2] || "";
      if (locked(el) || el.innerText.trim() === v) return;
      el.innerText = v; n++;
      el.dispatchEvent(new Event("input", { bubbles: true }));
    });
    return n;
  }
  function auto() {                         // once per line + year: names into a sheet with none yet; then empty boxes only
    if (!ready()) return;
    var key = cellsAt.scope;
    if (done[key] || cellsAt.period !== fyOf(cellsAt.today)) return;
    var ps = procs();
    if (ps.some(locked)) return;
    done[key] = 1;
    if (!ps.some(function (el) { return el.innerText.trim(); })) fill();
    fillExtras(true);
  }
  // toolbar button (shown in the Control Board header)
  var tb = document.querySelector(".toolbar"), btn = null;
  if (tb) {
    btn = document.createElement("button");
    btn.type = "button"; btn.className = "sm-fetch-btn";
    btn.textContent = "Fetch process names";
    btn.title = "Process names from Machine Master (stations as linked in Shift Allocation)";
    btn.disabled = true;
    var fb = tb.querySelector("button");
    if (fb) fb.parentNode.insertBefore(btn, fb); else tb.appendChild(btn);
    btn.addEventListener("click", function () {
      if (!sm || !sm.blocks) { alert("The line's machines are not loaded yet."); return; }
      if (!ready()) { alert("View only: the process names cannot be changed here."); return; }
      var ps = procs();
      if (ps.some(locked)) { alert("The process name boxes are locked."); return; }
      var have = ps.some(function (el) { return el.innerText.trim(); });
      var list = sm.blocks.map(function (b, i) {
        var ex = [sm.nums && sm.nums[i] ? "No. " + sm.nums[i] : "", sm.natures && sm.natures[i] ? sm.natures[i] : "",
                  sm.mins && sm.mins[i] ? "L" + sm.mins[i] : ""].filter(Boolean).join(", ");
        return (i + 1) + ". " + ([b[0], b[1]].filter(Boolean).join("  +  ") || "-") + (ex ? "   (" + ex + ")" : "");
      }).join("\n");
      var msg = (have ? "Replace the process names with" : "Fill the process names with") + " the machines of " +
                (sm.line_name || "this line") + " (Machine Master), and the process number / nature / min. skill from" +
                " Standard Data:\n\n" + list +
                (sm.skipped && sm.skipped.length ? "\n\nNot on the sheet (it has 6 blocks): " + sm.skipped.join(", ") : "");
      if (!confirm(msg)) return;
      fill();
      fillExtras(false);
    });
  }
  // operator list
  var cs = document.createElement("style");
  cs.textContent = ".sm-pick{position:fixed;left:0;top:0;right:0;bottom:0;z-index:99999;background:rgba(15,23,42,.45);" +
    "display:flex;align-items:flex-start;justify-content:center;padding-top:5vh;font-family:Arial,Helvetica,sans-serif}" +
    ".sm-pick-box{background:#fff;color:#0f172a;border-radius:10px;width:420px;max-width:92vw;max-height:84vh;display:flex;" +
    "flex-direction:column;box-shadow:0 14px 44px rgba(0,0,0,.35);overflow:hidden}" +
    ".sm-pick-hd{padding:12px 14px 8px;font-size:15px;font-weight:700}.sm-pick-hd small{display:block;font-size:12px;" +
    "font-weight:400;color:#64748b;margin-top:2px}.sm-pick-q{margin:0 14px 6px;padding:9px 11px;font-size:15px;border:1px solid #cbd5e1;" +
    "border-radius:8px;outline:none}.sm-pick-all{margin:0 14px 8px;font-size:13px;color:#334155;display:flex;align-items:center;gap:6px}" +
    ".sm-pick-ls{overflow-y:auto;border-top:1px solid #e2e8f0;flex:1;min-height:120px}" +
    ".sm-pick-it{display:flex;justify-content:space-between;gap:10px;width:100%;text-align:left;padding:10px 14px;border:0;" +
    "border-bottom:1px solid #f1f5f9;background:#fff;font-size:14px;cursor:pointer;color:#0f172a}" +
    ".sm-pick-it:hover,.sm-pick-it:focus{background:#eff6ff}.sm-pick-it span{color:#64748b;font-size:12px;white-space:nowrap}" +
    ".sm-pick-it.sm-cur{background:#dbeafe;font-weight:700}.sm-pick-ft{display:flex;justify-content:space-between;gap:8px;" +
    "padding:10px 14px;border-top:1px solid #e2e8f0}.sm-pick-ft button{padding:8px 14px;border-radius:8px;font-size:14px;cursor:pointer;" +
    "border:1px solid #cbd5e1;background:#fff;color:#334155}.sm-pick-ft .sm-clr{color:#c30010;border-color:#fca5a5}" +
    ".sm-pick-none{padding:14px;color:#64748b;font-size:13px}" +
    // 2026-12-12 (operator): "+ Add operator" in an empty name box; never printed, not on a locked box
    "tr.op-row input.inp-left::placeholder{color:#94a3b8;font-style:italic;opacity:1}" +
    "tr.op-row input.inp-left[data-cb-lock]::placeholder,tr.op-row input.inp-left[readonly]::placeholder{color:transparent}" +
    "@media print{tr.op-row input.inp-left::placeholder{color:transparent!important}}";
  document.head.appendChild(cs);
  var ov = null;
  function closePick() { if (ov && ov.parentNode) ov.parentNode.removeChild(ov); ov = null; }
  // 2026-12-12 (operator: "operator name ke sath uska code bhi bracket me") — "NAME (code)"; an OJT's placeholder
  // badge (OJT-001, no employee code yet) is not shown as a code
  function label(o) { return o.c && !/^OJT-\d+$/i.test(o.c) ? o.n + " (" + o.c + ")" : o.n; }
  // a long "NAME (code)" gets a smaller font so it fits the box (Save PDF copies the box's own font size)
  function fit(inp) {
    inp.style.fontSize = "";
    var fs = parseFloat(getComputedStyle(inp).fontSize) || 11;
    while (inp.value && inp.scrollWidth > inp.clientWidth + 1 && fs > 8) { fs -= 0.5; inp.style.fontSize = fs + "px"; }
  }
  function setName(inp, v) {
    inp.value = v;
    fit(inp);
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function openPick(inp, row) {
    closePick();
    var ops = (sm && sm.ops) || [], zone = sm ? sm.zone : null, all = zone == null;
    var z = parseFloat(document.documentElement.style.zoom) || 1;
    ov = document.createElement("div");
    ov.className = "sm-pick no-print cb-tip";
    if (z !== 1) ov.style.zoom = String(1 / z);          // the sheet zooms itself to fit; the list stays full size
    ov.innerHTML = '<div class="sm-pick-box" role="dialog"><div class="sm-pick-hd">Operator - row ' + row +
      '<small></small></div><input class="sm-pick-q" type="search" placeholder="Search name or code" autocomplete="off">' +
      '<label class="sm-pick-all"><input type="checkbox"> All zones</label><div class="sm-pick-ls"></div>' +
      '<div class="sm-pick-ft"><button type="button" class="sm-clr">Clear name</button><button type="button" class="sm-x">Close</button></div></div>';
    var box = ov.firstChild, q = box.querySelector(".sm-pick-q"), cb = box.querySelector(".sm-pick-all input"),
        ls = box.querySelector(".sm-pick-ls");
    box.querySelector("small").textContent = (sm && sm.line_name ? sm.line_name : "") + (sm && sm.zone_name ? " · " + sm.zone_name : "") +
      " · from Employee Master";
    if (zone == null) box.querySelector(".sm-pick-all").style.display = "none";
    cb.checked = all;
    var cur = String(inp.value || "").trim().toUpperCase();
    function isCur(o) { return cur && (label(o).toUpperCase() === cur || String(o.n || "").toUpperCase() === cur); }
    function render() {
      var t = q.value.trim().toUpperCase(), shown = 0;
      ls.innerHTML = "";
      var rows = ops.filter(function (o) {
        if (!cb.checked && zone != null && o.z !== zone) return false;
        return !t || String(o.n || "").toUpperCase().indexOf(t) >= 0 || String(o.c || "").toUpperCase().indexOf(t) >= 0;
      });
      if (t && !ops.some(function (o) { return String(o.n || "").toUpperCase() === t; })) {
        var u = document.createElement("button");
        u.type = "button"; u.className = "sm-pick-it"; u.textContent = "Use “" + q.value.trim().toUpperCase() + "” (not in Employee Master)";
        u.addEventListener("click", function () { setName(inp, q.value.trim().toUpperCase()); closePick(); });
        ls.appendChild(u);
      }
      rows.slice(0, 300).forEach(function (o) {
        var b = document.createElement("button");
        b.type = "button"; b.className = "sm-pick-it" + (isCur(o) ? " sm-cur" : "");
        var a = document.createElement("b"); a.style.fontWeight = "inherit"; a.textContent = o.n;
        var c = document.createElement("span");
        c.textContent = [o.c, o.s === 0 ? "OJT" : (o.s != null ? "L" + o.s : ""), cb.checked && o.zn ? o.zn : ""].filter(Boolean).join(" · ");
        b.appendChild(a); b.appendChild(c);
        b.addEventListener("click", function () { setName(inp, label(o)); closePick(); });
        ls.appendChild(b); shown++;
      });
      if (!shown && !t) {
        var nn = document.createElement("div"); nn.className = "sm-pick-none";
        nn.textContent = ops.length ? "No operator of this zone in Employee Master. Tick All zones." : "The operator list is not loaded yet.";
        ls.appendChild(nn);
      }
    }
    q.addEventListener("input", render);
    cb.addEventListener("change", render);
    box.querySelector(".sm-x").addEventListener("click", closePick);
    box.querySelector(".sm-clr").addEventListener("click", function () { setName(inp, ""); closePick(); });
    ov.addEventListener("click", function (e) { if (e.target === ov) closePick(); });
    ov.addEventListener("keydown", function (e) { if (e.key === "Escape") closePick(); });
    document.body.appendChild(ov);
    render();
    try { q.focus({ preventScroll: true }); } catch (x) { q.focus(); }
  }
  document.addEventListener("input", function (e) {   // a saved name put back by the auto-save: fit it too
    var t = e.target;
    if (t && t.matches && t.matches("tr.op-row input.inp-left")) fit(t);
  });
  names().forEach(function (inp, i) {
    inp.placeholder = "+ Add operator";
    inp.setAttribute("inputmode", "none");           // no on-screen keyboard: the list opens instead
    inp.setAttribute("autocomplete", "off");
    inp.title = "Tap to pick the operator from Employee Master";
    inp.style.cursor = "pointer";
    inp.addEventListener("click", function (e) {
      if (inp.readOnly || inp.hasAttribute("data-cb-lock")) return;     // locked: the auto-save shows why
      e.preventDefault();
      inp.blur();
      openPick(inp, i + 1);
    });
  });
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent) return;
    if (d.type === "cb-data" && "sm" in d) {
      sm = d.sm || null;
      if (btn) btn.disabled = !(sm && sm.blocks);
      setTimeout(auto, 150);
    } else if (d.type === "cb-cells") {
      cellsAt = { scope: String(d.scope || ""), canSave: !!d.canSave, period: String(d.period || ""), today: String(d.today || "") };
      setTimeout(auto, 150);                 // after the auto-save has put the saved entries in
    }
  });
})();
</script>
"""
# 2026-12-12 (operator, photo of the paper sheet: "Nature of process wali row me circle me A and I ka popup ya drop-down" and
# "input last process hai wahan tak hi show hone chahiye … last process ke baad blank column ho hi na").
#  - NATURE OF PROCESS box: a tap opens A (MARU-A process) / I (inspection process); shown as the letter in a red circle (SVG,
#    so Save PDF draws it).  The box keeps the letter, so the auto-save saves it as before.
#  - Process blocks after the last block with a process name are taken out of the table: their cells hidden, the cells that
#    span across them (titles, guideline, notes) made narrower, their <col> widths hidden - so the columns of every row stay
#    aligned and the other blocks get the width.  Hidden cells stay in the page (the auto-save keys never move).  A sheet with
#    no process name shows all 6.  "+ Add process" (header) shows one more block to type a name in.
SM_LAYOUT = r"""
<script>
/* MES Control Board - Skill Matrix: Nature of process A / I, blocks up to the last process (2026-12-12). */
(function () {
  var NB = 6, table = null, cols = [], info = [], extra = 0, scope = "", canSave = false, timer = null;
  var procs = [].slice.call(document.querySelectorAll(".v-proc"));
  if (procs.length !== 2 * NB) return;
  table = procs[0].closest("table");
  cols = [].slice.call(table.querySelectorAll("colgroup col"));
  // every cell with its first column and its own column span (rowspans followed), read once
  (function () {
    var taken = [];
    [].forEach.call(table.rows, function (tr, r) {
      taken[r] = taken[r] || [];
      var c = 0;
      [].forEach.call(tr.cells, function (td) {
        while (taken[r][c]) c++;
        var cs = td.colSpan || 1, rs = td.rowSpan || 1;
        for (var i = 0; i < rs; i++) { taken[r + i] = taken[r + i] || []; for (var j = 0; j < cs; j++) taken[r + i][c + j] = 1; }
        info.push({ td: td, start: c, span: cs });
        c += cs;
      });
    });
  })();
  function blockOfCol(c) { return c >= 3 && c < 3 + 2 * NB ? Math.floor((c - 3) / 2) : -1; }
  function shownBlocks() {
    var last = -1;
    for (var b = 0; b < NB; b++) if ((procs[2 * b].innerText + procs[2 * b + 1].innerText).trim()) last = b;
    if (last < 0) return NB;                         // no process name yet: the whole sheet
    return Math.min(NB, last + 1 + extra);
  }
  function layout() {
    timer = null;
    var n = shownBlocks();
    info.forEach(function (x) {
      var cut = 0;
      for (var c = x.start; c < x.start + x.span; c++) { var b = blockOfCol(c); if (b >= n) cut++; }
      var keep = x.span - cut;
      if (keep <= 0) { x.td.style.display = "none"; return; }
      x.td.style.display = "";
      if (x.td.colSpan !== keep) x.td.colSpan = keep;
    });
    cols.forEach(function (col, c) { var b = blockOfCol(c); col.style.display = b >= n ? "none" : ""; });
    document.documentElement.setAttribute("data-sm-blocks", String(n));
    if (addBtn) addBtn.style.display = canSave && n < NB ? "" : "none";
  }
  function soon() { if (!timer) timer = setTimeout(layout, 60); }
  document.addEventListener("input", function (e) {           // a name put in by MES / the auto-save
    var t = e.target;
    if (t && t.classList && t.classList.contains("v-proc") && document.activeElement !== t) soon();
  }, true);
  document.addEventListener("focusout", function (e) {        // typed: when the box is left
    if (e.target && e.target.classList && e.target.classList.contains("v-proc")) soon();
  }, true);
  var tb = document.querySelector(".toolbar"), addBtn = null;
  if (tb) {
    addBtn = document.createElement("button");
    addBtn.type = "button"; addBtn.className = "sm-add-btn"; addBtn.textContent = "+ Add process";
    addBtn.title = "Show one more process block to type a process name in";
    addBtn.style.display = "none";
    var fb = tb.querySelector("button");
    if (fb) fb.parentNode.insertBefore(addBtn, fb); else tb.appendChild(addBtn);
    addBtn.addEventListener("click", function () { extra++; layout(); });
  }

  // NATURE OF PROCESS: A / I in a red circle
  var natRow = null;
  [].some.call(table.rows, function (tr) { if (/NATURE OF PROCESS/.test(tr.textContent)) { natRow = tr; return true; } return false; });
  var nats = natRow ? [].slice.call(natRow.querySelectorAll("input.inp")).slice(0, NB) : [];
  var ns = document.createElement("style");
  ns.textContent = "td.sm-nat{position:relative;cursor:pointer}td.sm-nat input.inp{color:transparent!important;caret-color:transparent;cursor:pointer}" +
    ".sm-nat-ch{display:flex;flex-direction:column;gap:10px;padding:6px 14px 4px}.sm-nat-ch button{display:flex;align-items:center;gap:12px;" +
    "padding:10px 12px;border:1px solid #cbd5e1;border-radius:10px;background:#fff;font-size:15px;cursor:pointer;text-align:left;color:#0f172a}" +
    ".sm-nat-ch button.sm-cur{background:#fee2e2;border-color:#fca5a5;font-weight:700}" +
    ".sm-nat-ch b{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border:2px solid #d61f26;border-radius:50%;" +
    "color:#d61f26;font-size:17px;flex-shrink:0}";
  document.head.appendChild(ns);
  function natDraw(inp) {
    var td = inp.closest("td"), old = td.querySelector("svg.sm-natsvg");
    if (old) old.parentNode.removeChild(old);
    var v = String(inp.value || "").trim().toUpperCase();
    if (!v) return;
    var w = td.clientWidth, h = td.clientHeight, r = Math.max(6, Math.min(h / 2 - 2, 10.5)), one = v.length <= 2;
    var esc = v.replace(/&/g, "&amp;").replace(/</g, "&lt;");
    td.insertAdjacentHTML("beforeend", '<svg class="sm-natsvg" xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h +
      '" viewBox="0 0 ' + w + " " + h + '" style="position:absolute;left:0;top:0;pointer-events:none">' +
      (one ? '<ellipse cx="' + (w / 2) + '" cy="' + (h / 2) + '" rx="' + (r * 1.35).toFixed(1) + '" ry="' + r.toFixed(1) +
             '" fill="none" stroke="#d61f26" stroke-width="1.6"/>' : "") +
      '<text x="' + (w / 2) + '" y="' + (h / 2) + '" dy="0.36em" text-anchor="middle" font-family="Arial, Helvetica, sans-serif" font-weight="700" font-size="' +
      (one ? 14 : 10) + '" fill="#d61f26">' + esc + "</text></svg>");
  }
  function closeCh(ov) { if (ov && ov.parentNode) ov.parentNode.removeChild(ov); }
  function openCh(inp, b) {
    var z = parseFloat(document.documentElement.style.zoom) || 1, cur = String(inp.value || "").trim().toUpperCase();
    var ov = document.createElement("div");
    ov.className = "sm-pick no-print cb-tip";
    if (z !== 1) ov.style.zoom = String(1 / z);
    ov.innerHTML = '<div class="sm-pick-box" role="dialog" style="width:340px"><div class="sm-pick-hd">Nature of process<small></small></div>' +
      '<div class="sm-nat-ch"><button type="button" data-v="A"><b>A</b>MARU-A process</button>' +
      '<button type="button" data-v="I"><b>I</b>Inspection process</button></div>' +
      '<div class="sm-pick-ft"><button type="button" class="sm-clr">Clear</button><button type="button" class="sm-x">Close</button></div></div>';
    var p1 = procs[2 * b].innerText.trim(), p2 = procs[2 * b + 1].innerText.trim();
    ov.querySelector("small").textContent = "Block " + (b + 1) + (p1 || p2 ? " · " + [p1, p2].filter(Boolean).join(" + ") : "");
    [].forEach.call(ov.querySelectorAll(".sm-nat-ch button"), function (bt) {
      if (bt.getAttribute("data-v") === cur) bt.classList.add("sm-cur");
      bt.addEventListener("click", function () { set(bt.getAttribute("data-v")); });
    });
    function set(v) {
      inp.value = v;
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      inp.dispatchEvent(new Event("change", { bubbles: true }));
      closeCh(ov);
    }
    ov.querySelector(".sm-clr").addEventListener("click", function () { set(""); });
    ov.querySelector(".sm-x").addEventListener("click", function () { closeCh(ov); });
    ov.addEventListener("click", function (e) { if (e.target === ov) closeCh(ov); });
    document.body.appendChild(ov);
  }
  nats.forEach(function (inp, b) {
    var td = inp.closest("td");
    td.classList.add("sm-nat");
    inp.setAttribute("inputmode", "none"); inp.setAttribute("autocomplete", "off");
    inp.title = "Tap: A = MARU-A process, I = inspection process";
    natDraw(inp);
    try { new ResizeObserver(function () { natDraw(inp); }).observe(td); } catch (x) { /* drawn on change only */ }
    td.addEventListener("click", function (e) {
      if (inp.readOnly || inp.hasAttribute("data-cb-lock")) return;     // locked: the auto-save says why
      e.preventDefault(); inp.blur();
      openCh(inp, b);
    });
    inp.addEventListener("keydown", function (e) { if (e.key.length === 1 || e.key === "Backspace" || e.key === "Delete") e.preventDefault(); });
  });
  document.addEventListener("input", function (e) {
    var t = e.target, i = nats.indexOf(t);
    if (i >= 0) natDraw(t);
  });

  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent || d.type !== "cb-cells") return;
    var sc = String(d.scope || "");
    if (sc !== scope) { scope = sc; extra = 0; }
    canSave = !!d.canSave;
    setTimeout(layout, 200);                // after the auto-save has put the saved entries in
  });
  layout();
})();
</script>
"""
# 2026-12-12 (operator, photo of the PLAN / ACTUAL rows: "plan and actual hai usme jo process number hai unka dropdown de de
# and ek month me multiple process number input honge … jaise rec ke case me apr ke plan me mai 40,50 likhunga … prepared,
# checked and approved me signature box lagaa de, updation date me date fill hogi user select karega, sign me signature box …
# sheet every 3 month me revise hoti hai").
#  - PLAN / ACTUAL month box: a tap opens the sheet's process numbers (PROCESS NUMBER row; Standard Data while that row is
#    empty), several may be ticked; kept as "40,50" in the box (saved as typed), drawn as SVG text that wraps to fit.
#  - UPDATION DATE box: a tap opens that month's calendar (no later than today); kept as DD-MM-YYYY, drawn on 2 lines.
#    2026-12-14 (operator): not tied to the column's month — ‹ › to any month from the year's April up to today.
#  - 2026-12-14: the blank box left of APR in the SIGN. row = a plain sign box, signed once (slot "year" = the sheet's
#    April, internal; operator: "normal sign box jaisa, whole year nahi chahiye" -> no year wording on the sheet).
#  - SIGN. box of a month and PREPARED / CHECKED / APPROVED BY: sign boxes (SignPad on the Control Board, cb_approval
#    /direct, doc skill-matrix).  PREPARED / CHECKED / APPROVED belong to the 3-month revision shown under them
#    (Apr-Jun, Jul-Sep, Oct-Dec, Jan-Mar): empty again at the next revision; the old signs stay in its saved copy.
#  The boxes the auto-save numbers are all kept (hidden or drawn over); everything added is a plain element (no onclick).
SM_PLAN = r"""
<script>
/* MES Control Board - Skill Matrix: PLAN / ACTUAL process numbers, UPDATION DATE, SIGN boxes (2026-12-12). */
(function () {
  var MON = ["APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC", "JAN", "FEB", "MAR"];
  var QL = { "04": "APR - JUN", "07": "JUL - SEP", "10": "OCT - DEC", "01": "JAN - MAR" };
  var table = document.querySelector(".page-container table");
  if (!table) return;
  var cells = { period: "", today: "", canSave: false, scope: "" }, sg = null, sm = null;
  var mc = document.createElement("canvas").getContext("2d");
  function rowWith(re) { return [].filter.call(table.rows, function (t) { return re.test(t.textContent); })[0] || null; }
  function zoomFix(ov) { var z = parseFloat(document.documentElement.style.zoom) || 1; if (z !== 1) ov.style.zoom = String(1 / z); }
  function esc(t) { return String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  function locked(inp) { return !inp || inp.readOnly || inp.hasAttribute("data-cb-lock"); }
  function fire(inp, v) {
    inp.value = v;
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function fyMonths() {
    var m = /^(\d{4})-\d{2}$/.exec(cells.period);
    if (!m) return null;
    var y = +m[1];
    return MON.map(function (_, i) { var mm = (i + 3) % 12 + 1; return (i < 9 ? y : y + 1) + "-" + (mm < 10 ? "0" : "") + mm; });
  }
  function tmon() { return String(cells.today || "").slice(0, 7); }
  var st = document.createElement("style");
  st.textContent = "td.sm-pn,td.sm-ud,td.sm-sg{position:relative}" +
    "td.sm-pn input.inp,td.sm-ud input.inp{color:transparent!important;caret-color:transparent;cursor:pointer}" +
    "td.sm-pn,td.sm-ud,td.sm-sg,.sm-sbox{cursor:pointer}td.sm-sg>input.inp{visibility:hidden}" +
    ".sm-ph{position:absolute;left:0;top:0;right:0;bottom:0;display:flex;align-items:center;justify-content:center;" +
    "color:#94a3b8;font-size:11px;font-weight:400;pointer-events:none;white-space:nowrap;overflow:hidden}" +
    // 2026-12-16: browser — ✓ Approve (the sheet's approver only) instead of the sign pad
    ".sm-ph.sm-ap>b{display:inline-flex;align-items:center;padding:1px 9px;border:1px solid #15803d;border-radius:4px;background:#16a34a;" +
    "color:#fff;font:bold 10.5px/1.35 Arial,Helvetica,sans-serif}td.sm-sg .sm-ph.sm-ap>b{padding:0 3px;font-size:10px}" +
    ".sm-sbox{position:relative;display:inline-block;width:190px;height:42px;border-bottom:1px solid #000;vertical-align:bottom}" +
    "img.sm-signimg{position:absolute;pointer-events:none}" +
    ".sm-rev{text-align:right;padding:0 30px 4px;font-size:10.5px;font-weight:700;color:#111}" +
    "td[id^=guideIcon]+td{color:#5b3fa0!important}.sm-legred{color:#d10000!important}" +   // 2026-12-21 (operator)
    ".sm-pn-ls{display:flex;flex-wrap:wrap;gap:8px;padding:6px 14px 10px}.sm-pn-ls button{min-width:62px;padding:10px 12px;" +
    "border:1px solid #cbd5e1;border-radius:10px;background:#fff;font-size:16px;font-weight:700;cursor:pointer;color:#0f172a}" +
    ".sm-pn-ls button.sm-on{background:#1d4ed8;border-color:#1d4ed8;color:#fff}" +
    ".sm-pn-sel{padding:0 14px 8px;font-size:13px;color:#334155}" +
    ".sm-cal{padding:4px 14px 8px}.sm-cal table{border-collapse:collapse;width:100%}.sm-cal th{font-size:11px;color:#64748b;" +
    "padding:4px 0;font-weight:600}.sm-cal td{padding:2px;text-align:center}.sm-cal button{width:100%;padding:9px 0;border:1px solid #e2e8f0;" +
    "border-radius:8px;background:#fff;font-size:15px;cursor:pointer;color:#0f172a}.sm-cal button:disabled{color:#cbd5e1;cursor:default;" +
    "background:#f8fafc}.sm-cal button.sm-on{background:#1d4ed8;border-color:#1d4ed8;color:#fff;font-weight:700}" +
    ".sm-cal button.sm-td{border-color:#1d4ed8}" +
    ".sm-cal-nav{display:flex;align-items:center;justify-content:space-between;padding:2px 2px 8px}" +
    ".sm-cal-nav b{font-size:15px;color:#0f172a;letter-spacing:.3px}" +
    ".sm-cal .sm-cal-nav button{width:48px;padding:5px 0;font-size:22px;line-height:1;font-weight:700}";
  document.head.appendChild(st);
  function overlay(title, sub, body, width) {
    var ov = document.createElement("div");
    ov.className = "sm-pick no-print cb-tip";
    zoomFix(ov);
    ov.innerHTML = '<div class="sm-pick-box" role="dialog" style="width:' + (width || 380) + 'px"><div class="sm-pick-hd"></div>' +
      '<div class="sm-body"></div><div class="sm-pick-ft"></div></div>';
    ov.querySelector(".sm-pick-hd").innerHTML = esc(title) + "<small>" + esc(sub || "") + "</small>";
    ov.querySelector(".sm-body").appendChild(body);
    ov.addEventListener("click", function (e) { if (e.target === ov) close(); });
    ov.addEventListener("keydown", function (e) { if (e.key === "Escape") close(); });
    function close() { if (ov.parentNode) ov.parentNode.removeChild(ov); }
    function btn(text, cls, fn) {
      var b = document.createElement("button");
      b.type = "button"; b.textContent = text; if (cls) b.className = cls;
      b.addEventListener("click", fn);
      ov.querySelector(".sm-pick-ft").appendChild(b);
      return b;
    }
    document.body.appendChild(ov);
    return { close: close, btn: btn };
  }
  // SVG text over a box whose own text is transparent (Save PDF draws the SVG)
  function svgText(td, cls, lines, fs, color) {
    var old = td.querySelector("svg." + cls);
    if (old) old.parentNode.removeChild(old);
    if (!lines || !lines.length) return;
    var w = td.clientWidth, h = td.clientHeight;
    if (!w || !h) return;
    var lh = fs * 1.12, y0 = h / 2 - (lines.length - 1) * lh / 2;
    var ts = lines.map(function (l, i) {
      return '<tspan x="' + (w / 2) + '" y="' + (y0 + i * lh).toFixed(1) + '" dy="0.36em">' + esc(l) + "</tspan>";
    }).join("");
    td.insertAdjacentHTML("beforeend", '<svg class="' + cls + '" xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h +
      '" viewBox="0 0 ' + w + " " + h + '" style="position:absolute;left:0;top:0;pointer-events:none">' +
      '<text text-anchor="middle" font-family="Arial, Helvetica, sans-serif" font-weight="700" font-size="' + fs + '" fill="' +
      (color || "#000") + '">' + ts + "</text></svg>");
  }
  function pack(toks, max) {          // "40,50,60" -> lines that fit the width; a comma stays at the end of a broken line
    var out = [], cur = "";
    toks.forEach(function (t, i) {
      var x = cur ? cur + "," + t : t, last = i === toks.length - 1;
      if (cur && mc.measureText(last ? x : x + ",").width > max) { out.push(cur + ","); cur = t; } else cur = x;
    });
    if (cur) out.push(cur);
    return out;
  }

  // ── PLAN / ACTUAL: process numbers ──
  var numRow = rowWith(/PROCESS NUMBER/);
  var numInp = numRow ? [].slice.call(numRow.querySelectorAll("input.inp")).slice(0, 6) : [];
  function split(v) { return String(v || "").toUpperCase().split(/[\/,;+&]+|\s+/).map(function (t) { return t.trim(); }).filter(Boolean); }
  function pnList() {
    var nb = +(document.documentElement.getAttribute("data-sm-blocks") || 6), out = [], seen = {};
    function add(t) { if (!seen[t]) { seen[t] = 1; out.push(t); } }
    numInp.slice(0, nb).forEach(function (i) { split(i.value).forEach(add); });
    if (!out.length && sm && sm.nums) sm.nums.forEach(function (v) { split(v).forEach(add); });
    return out;
  }
  var pn = [];
  [].forEach.call(table.querySelectorAll("tr.op-row td.pa-label"), function (lab) {
    var kind = lab.textContent.trim().toUpperCase(), tr = lab.parentNode;
    var first = kind === "PLAN" ? tr : tr.previousElementSibling;
    var nameInp = first ? first.querySelector("input.inp-left") : null;
    var sno = first && first.cells[0] ? first.cells[0].textContent.trim() : "";
    var m = 0;
    for (var td = lab.nextElementSibling; td; td = td.nextElementSibling) {
      var inp = td.querySelector("input.inp");
      if (!inp) continue;
      pn.push({ td: td, inp: inp, kind: kind, m: m++, name: nameInp, sno: sno });
    }
  });
  function pnDraw(c) {
    var toks = String(c.inp.value || "").split(/\s*,\s*/).filter(Boolean), w = c.td.clientWidth - 3, h = c.td.clientHeight - 1;
    if (!toks.length || w <= 0) { svgText(c.td, "sm-pnsvg", null); return; }
    var fs = 10.5, lines;
    for (;;) {
      mc.font = "bold " + fs + "px Arial, Helvetica, sans-serif";
      lines = pack(toks, w);
      var ok = lines.length * fs * 1.12 <= h && lines.every(function (l) { return mc.measureText(l).width <= w; });
      if (ok || fs <= 6) break;
      fs -= 0.5;
    }
    svgText(c.td, "sm-pnsvg", lines, fs);
  }
  function openPn(c) {
    var list = pnList(), cur = String(c.inp.value || "").split(/\s*,\s*/).filter(Boolean), on = {};
    cur.forEach(function (t) { on[t] = 1; if (list.indexOf(t) < 0) list.push(t); });
    var ms = fyMonths(), body = document.createElement("div");
    body.innerHTML = '<div class="sm-pn-ls"></div><div class="sm-pn-sel"></div>';
    var ls = body.firstChild, sel = body.lastChild;
    function show() {
      var picked = list.filter(function (t) { return on[t]; });
      sel.textContent = picked.length ? "Selected: " + picked.join(", ") : "Tick one or more process numbers.";
    }
    if (!list.length) {
      ls.innerHTML = '<div class="sm-pick-none">No process number on this sheet yet: fill the PROCESS NUMBER row ' +
        "(Standard Data &rarr; Skill Matrix) first.</div>";
    }
    list.forEach(function (t) {
      var b = document.createElement("button");
      b.type = "button"; b.textContent = t; if (on[t]) b.className = "sm-on";
      b.addEventListener("click", function () { on[t] = !on[t]; b.className = on[t] ? "sm-on" : ""; show(); });
      ls.appendChild(b);
    });
    show();
    var who = c.name && c.name.value ? c.name.value : "row " + c.sno;
    var o = overlay(c.kind + " · " + MON[c.m] + (ms ? " " + ms[c.m].slice(0, 4) : ""), who + " · process number(s)", body, 400);
    o.btn("Clear", "sm-clr", function () { fire(c.inp, ""); o.close(); });
    o.btn("Done", "", function () { fire(c.inp, list.filter(function (t) { return on[t]; }).join(",")); o.close(); });
  }

  // ── UPDATION DATE: a date of that month ──
  var udRow = rowWith(/UPDATION DATE/);
  var ud = udRow ? [].slice.call(udRow.querySelectorAll("input.inp")).slice(0, 12).map(function (inp, i) {
    return { td: inp.closest("td"), inp: inp, m: i };
  }) : [];
  // 2026-12-21 (operator: "first wale box me date nahi aati usme bhi date select karne ka option"): the blank box left of
  // APR gets a date too.  Its own id (#sm-ud0): the auto-save's numbered boxes do not move.
  if (ud.length) {
    var u0 = ud[0].td.previousElementSibling;
    while (u0 && u0.tagName !== "TD") u0 = u0.previousElementSibling;     // the <script> that wrote the months sits between
    if (u0 && !u0.querySelector("input, select, textarea") && !/UPDATION/.test(u0.textContent)) {
      var i0 = document.createElement("input");
      i0.type = "text"; i0.className = "inp"; i0.id = "sm-ud0";
      u0.appendChild(i0);
      ud.unshift({ td: u0, inp: i0, m: 0, first: true });
    }
  }
  function udDraw(c) {
    var v = String(c.inp.value || "").trim(), w = c.td.clientWidth - 3;
    if (!v || w <= 0) { svgText(c.td, "sm-udsvg", null); return; }
    var fs = 9.5;
    mc.font = "bold " + fs + "px Arial, Helvetica, sans-serif";
    while (mc.measureText(v).width > w && fs > 8) { fs -= 0.5; mc.font = "bold " + fs + "px Arial, Helvetica, sans-serif"; }
    var lines = mc.measureText(v).width <= w ? [v] : (/^\d{2}-\d{2}-\d{4}$/.test(v) ? [v.slice(0, 6), v.slice(6)] : [v]);
    if (lines.length > 1) fs = 9;
    svgText(c.td, "sm-udsvg", lines, fs);
  }
  // 2026-12-14 (operator): "updation date ke liye month se koi link nahi … baki month bhi aane chahiye kyonki yeh user par
  // depend hai wo kabhi bhi update kar sakta hai".  The calendar opens on the box's own date (else the column's month, else
  // this month); ‹ › go to any month from the year's April up to this month.  Never a day after today.
  var MN = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
  function addMon(ym, k) {
    var t = +ym.slice(0, 4) * 12 + (+ym.slice(5, 7) - 1) + k, m = t % 12 + 1;
    return Math.floor(t / 12) + "-" + (m < 10 ? "0" : "") + m;
  }
  function openCal(c) {
    var ms = fyMonths();
    if (!ms) return;
    var today = String(cells.today || ""), first = ms[0], last = today ? today.slice(0, 7) : ms[11];
    if (last < first) last = first;
    var p = /^(\d{2})-(\d{2})-(\d{4})$/.exec(String(c.inp.value || "").trim());
    var pv = p ? p[3] + "-" + p[2] : "", pd = p ? +p[1] : 0;
    var view = pv && pv >= first && pv <= last ? pv : (ms[c.m] <= last ? ms[c.m] : last);
    var body = document.createElement("div");
    body.className = "sm-cal";
    body.innerHTML = '<div class="sm-cal-nav"><button type="button" data-nav="-1" aria-label="Previous month">&lsaquo;</button>' +
      '<b></b><button type="button" data-nav="1" aria-label="Next month">&rsaquo;</button></div><div class="sm-cal-grid"></div>';
    var nav = body.firstChild, grid = body.lastChild, o = null;
    function draw() {
      var y = +view.slice(0, 4), mo = +view.slice(5, 7);
      var n = new Date(y, mo, 0).getDate(), off = (new Date(y, mo - 1, 1).getDay() + 6) % 7;
      var h = "<table><tr>" + ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].map(function (d) { return "<th>" + d + "</th>"; }).join("") + "</tr><tr>";
      for (var i = 0; i < off; i++) h += "<td></td>";
      for (var d = 1; d <= n; d++) {
        var iso = view + "-" + (d < 10 ? "0" : "") + d, fut = today && iso > today;
        h += '<td><button type="button" data-d="' + d + '"' + (fut ? " disabled" : "") + ' class="' +
             (view === pv && d === pd ? "sm-on" : "") + (iso === today ? " sm-td" : "") + '">' + d + "</button></td>";
        if ((off + d) % 7 === 0 && d < n) h += "</tr><tr>";
      }
      grid.innerHTML = h + "</tr></table>";
      nav.querySelector("b").textContent = MN[mo - 1] + " " + y;
      nav.querySelector('[data-nav="-1"]').disabled = view <= first;
      nav.querySelector('[data-nav="1"]').disabled = view >= last;
      [].forEach.call(grid.querySelectorAll("button[data-d]"), function (b) {
        b.addEventListener("click", function () {
          var dd = +b.getAttribute("data-d");
          fire(c.inp, (dd < 10 ? "0" : "") + dd + "-" + (mo < 10 ? "0" : "") + mo + "-" + y);
          if (o) o.close();
        });
      });
    }
    [].forEach.call(nav.querySelectorAll("button[data-nav]"), function (b) {
      b.addEventListener("click", function () {
        var v = addMon(view, +b.getAttribute("data-nav"));
        if (v >= first && v <= last) { view = v; draw(); }
      });
    });
    draw();
    o = overlay("Updation date" + (c.first ? "" : " · " + MON[c.m] + " " + ms[c.m].slice(0, 4)), "Pick the day the sheet was updated (‹ › for another month)", body, 360);
    o.btn("Clear", "sm-clr", function () { fire(c.inp, ""); o.close(); });
    o.btn("Close", "sm-x", function () { o.close(); });
  }

  // a chooser box: no typing, a tap opens the chooser (a locked box: the auto-save says why)
  function chooser(list, cls, draw, open) {
    list.forEach(function (c) {
      c.td.classList.add(cls);
      c.inp.setAttribute("inputmode", "none"); c.inp.setAttribute("autocomplete", "off");
      c.td.addEventListener("click", function (e) {
        if (locked(c.inp)) return;
        e.preventDefault(); c.inp.blur();
        open(c);
      });
      c.inp.addEventListener("keydown", function (e) { if (e.key.length === 1 || e.key === "Backspace" || e.key === "Delete") e.preventDefault(); });
      draw(c);
    });
  }
  chooser(pn, "sm-pn", pnDraw, openPn);
  chooser(ud, "sm-ud", udDraw, openCal);
  var byInp = new Map();
  pn.forEach(function (c) { byInp.set(c.inp, [c, pnDraw]); });
  ud.forEach(function (c) { byInp.set(c.inp, [c, udDraw]); });
  document.addEventListener("input", function (e) { var x = byInp.get(e.target); if (x) x[1](x[0]); });
  var byTd = new Map();
  pn.forEach(function (c) { byTd.set(c.td, [c, pnDraw]); });
  ud.forEach(function (c) { byTd.set(c.td, [c, udDraw]); });
  try {
    var ro = new ResizeObserver(function (es) { es.forEach(function (en) { var x = byTd.get(en.target); if (x) x[1](x[0]); }); });
    byTd.forEach(function (_, td) { ro.observe(td); });
  } catch (x) { /* old browser: drawn on change only */ }

  // ── signs: SIGN. per month, PREPARED / CHECKED / APPROVED BY per revision ──
  var sgRow = rowWith(/SIGN\./);
  var sgs = sgRow ? [].slice.call(sgRow.querySelectorAll("input.inp")).slice(0, 12).map(function (inp, i) {
    var td = inp.closest("td");
    td.classList.add("sm-sg");
    return { td: td, m: i };
  }) : [];
  // 2026-12-14 (operator: "isme ek column blank hai usme bhi sign ka option de de" — the blank box left of APR, under
  // PLAN / ACTUAL): a plain sign box, signed once (kept as slot "year" on the sheet's April; no year wording — operator)
  var ySg = null;
  if (sgs.length) {
    var yTd = sgs[0].td.previousElementSibling;
    while (yTd && yTd.tagName !== "TD") yTd = yTd.previousElementSibling;     // the <script> that wrote the months sits between
    if (yTd && !yTd.querySelector("input, select, textarea")) { yTd.classList.add("sm-sg"); ySg = { td: yTd }; }
  }
  var SLOTS = ["prep", "chk", "appr"], NAMES = ["PREPARED BY", "CHECKED BY", "APPROVED BY"];
  var foot = document.querySelector(".sign-footer");
  var pca = foot ? [].slice.call(foot.querySelectorAll(".sign-item")).slice(0, 3).map(function (it, i) {
    var inp = it.querySelector("input.sign-line");
    if (inp) inp.style.display = "none";          // kept (the auto-save numbers it), never shown
    var box = document.createElement("div");
    box.className = "sm-sbox";
    it.appendChild(box);
    return { td: box, slot: SLOTS[i], name: NAMES[i] };
  }) : [];
  var rev = null;
  // 2026-12-21 (operator: "revision wali line ko hata de"): no REVISION line (the signs still follow the 3-month revision)
  // 2026-12-14 (operator): the FORMAT NO. line at the very bottom, under PREPARED / CHECKED / APPROVED and the revision
  // (cb-pdf.js puts it under the main table otherwise, as on the other sheets where the signs are inside the table)
  document.documentElement.setAttribute("data-cb-format-last", "");
  function canSign() { return !!(sg && sg.can_sign && cells.canSave); }
  function fitImg(img, box) {
    var bw = box.clientWidth - 2, bh = box.clientHeight - 2, iw = img.naturalWidth, ih = img.naturalHeight;
    if (!bw || !bh || !iw || !ih) return;
    var k = Math.min(bw / iw, bh / ih), w = iw * k, h = ih * k;
    img.style.width = w.toFixed(1) + "px"; img.style.height = h.toFixed(1) + "px";
    img.style.left = (1 + (bw - w) / 2).toFixed(1) + "px"; img.style.top = (1 + (bh - h) / 2).toFixed(1) + "px";
  }
  function paint(box, sign, ph, title, del) {
    [].slice.call(box.querySelectorAll("img.sm-signimg, .sm-ph, .cb-sdel")).forEach(function (n) { n.parentNode.removeChild(n); });
    box.title = title || "";
    if (sign && sign.image) {
      var img = document.createElement("img");
      img.className = "sm-signimg"; img.alt = "Sign";
      img.onload = function () { fitImg(img, box); };
      img.src = sign.image;
      box.appendChild(img);
      if (img.complete) fitImg(img, box);
      // 2026-12-18: the admin's × (SIGN_DEL)
      if (del && sg && sg.unsign && window.cbSignDel) window.cbSignDel(box, { sm: 1, slot: del.slot, month: del.month, label: del.label });
    } else if (ph) {
      var s = document.createElement("span");
      s.className = "sm-ph no-print";
      if (sg && sg.approve) { s.className += " sm-ap"; var bb = document.createElement("b"); bb.textContent = ph; s.appendChild(bb); }
      else s.textContent = ph;
      box.appendChild(s);
    }
  }
  function when(at) {
    var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(at || ""));
    return m ? m[3] + "-" + m[2] + "-" + m[1] + " " + m[4] + ":" + m[5] : "";
  }
  function drawSigns() {
    var ms = fyMonths(), tm = tmon(), can = canSign(), ap = !!(sg && sg.approve);   // 2026-12-16: ap = browser
    sgs.forEach(function (c) {
      var mo = ms ? ms[c.m] : "", s = sg && sg.months ? sg.months[mo] : null;
      paint(c.td, s, can && mo && tm && mo <= tm ? (ap ? "✓" : "✍") : "", s ? "Signed " + when(s.at) : (ap && can ? "Tap to approve" : ""),
            mo ? { slot: "sign", month: mo, label: "Skill Matrix · SIGN. " + MON[c.m] + " " + mo.slice(0, 4) } : null);
    });
    if (ySg) {
      var ys = sg ? sg.year : null;
      paint(ySg.td, ys, can && ms && tm && ms[0] <= tm ? (ap ? "✓" : "✍") : "",
            ys ? "Signed " + when(ys.at) : (ap && can ? "Tap to approve" : ""),
            ms ? { slot: "year", month: ms[0], label: "Skill Matrix · SIGN." } : null);
    }
    var q = sg ? sg.q_now : null, qs = q && sg.quarters ? (sg.quarters[q] || {}) : {};
    pca.forEach(function (c) {
      var s = qs[c.slot];
      paint(c.td, s, can && q && tm && q <= tm ? (ap ? "✓ Approve" : "✍ tap to sign") : "", s ? "Signed " + when(s.at) : "",
            q ? { slot: c.slot, month: q, label: "Skill Matrix · " + c.name + " · " + QL[q.slice(5, 7)] + " " + q.slice(0, 4) } : null);
    });
    if (rev) rev.textContent = q ? "REVISION: " + QL[q.slice(5, 7)] + " " + q.slice(0, 4) : "";
  }
  function ask(slot, month, label) {
    try { window.parent.postMessage({ type: "cb-sign-open", sm: 1, slot: slot, month: month, label: label }, "*"); } catch (x) { /* no parent */ }
  }
  sgs.forEach(function (c) {
    c.td.addEventListener("click", function () {
      var ms = fyMonths(), mo = ms ? ms[c.m] : "";
      if (!mo || !canSign() || (sg.months && sg.months[mo])) return;
      if (mo > tmon()) { alert(MON[c.m] + " " + mo.slice(0, 4) + " has not started yet."); return; }
      ask("sign", mo, "Skill Matrix · SIGN. " + MON[c.m] + " " + mo.slice(0, 4));
    });
  });
  if (ySg) ySg.td.addEventListener("click", function () {
    var ms = fyMonths(), fy0 = ms ? ms[0] : "";
    if (!fy0 || !canSign() || sg.year) return;
    if (fy0 > tmon()) { alert("This sheet has not started yet."); return; }
    ask("year", fy0, "Skill Matrix · SIGN.");
  });
  pca.forEach(function (c) {
    c.td.addEventListener("click", function () {
      var q = sg ? sg.q_now : null;
      if (!q || !canSign() || ((sg.quarters || {})[q] || {})[c.slot]) return;
      if (q > tmon()) { alert("This revision has not started yet."); return; }
      ask(c.slot, q, "Skill Matrix · " + c.name + " · " + QL[q.slice(5, 7)] + " " + q.slice(0, 4));
    });
  });
  try {
    var ro2 = new ResizeObserver(function (es) {
      es.forEach(function (en) { var img = en.target.querySelector("img.sm-signimg"); if (img) fitImg(img, en.target); });
    });
    sgs.forEach(function (c) { ro2.observe(c.td); });
    pca.forEach(function (c) { ro2.observe(c.td); });
    if (ySg) ro2.observe(ySg.td);
  } catch (x) { /* drawn once */ }

  // 2026-12-14 (operator: "sheet par ek save button bhi laga de kyonki auto me data save nahi ho raha hai"): Save (also in
  // the Control Board header) sends every box not saved yet; the header note says "Saving…" / "Saved" / "All saved".
  var tbs = document.querySelector(".toolbar");
  if (tbs) {
    var svb = document.createElement("button");
    svb.type = "button"; svb.className = "sm-save-btn"; svb.textContent = "Save";
    svb.title = "Save every change on this sheet now";
    var pb = tbs.querySelector("button.cb-pdf-btn, button[onclick]");
    if (pb) pb.parentNode.insertBefore(svb, pb); else tbs.appendChild(svb);
    svb.addEventListener("click", function () {
      var a = document.activeElement;
      if (a && a !== document.body && a.blur) a.blur();        // a box still being typed in: its text goes too
      setTimeout(function () { if (window.cbSaveAll) window.cbSaveAll(); }, 0);
    });
  }

  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent) return;
    if (d.type === "cb-cells") {
      cells = { period: String(d.period || ""), today: String(d.today || ""), canSave: !!d.canSave, scope: String(d.scope || "") };
      setTimeout(function () { pn.forEach(pnDraw); ud.forEach(udDraw); drawSigns(); }, 250);
    } else if (d.type === "cb-sm-signs") {
      sg = d;
      drawSigns();
    } else if (d.type === "cb-data" && "sm" in d) {
      sm = d.sm || null;
    }
  });
  drawSigns();
})();
</script>
"""
# 2026-12-17 (operator: "skill matrix me all operator name row fill ho toh neeche blank row auto add ho jaye"):
# operator rows 11-40 are made (hidden) right after the sheet's own 10, BEFORE the other Skill Matrix scripts, so the
# operator list, font fit, PLAN / ACTUAL chooser and the block layout work on them as on rows 1-10.  Every box in them
# has an id (#smr<row>-<n>): the auto-save keys them by id, so no saved box of rows 1-10 or the footer (keyed by
# position) moves; their click marks (photo, circles) come after all the others (k76…).  A row shows when it holds
# anything, and ONE blank row more when every shown row has an operator name (never on a read-only sheet);
# that blank row is screen-only (cb-screen): Save PDF and Print leave it out.
SM_ROWS_MAX = 40
SM_ROWS = r"""
<script>
(function () {
  var MAX = %d, body = document.getElementById("operatorBody");
  if (!body) return;
  var trs = body.querySelectorAll("tr.op-row");
  if (trs.length < 2 || trs.length %% 2) return;
  var N0 = trs.length / 2, a = trs[trs.length - 2], b = trs[trs.length - 1];
  var st = document.createElement("style");
  st.textContent = "tr.sm-xrow.sm-blank.cb-screen{display:table-row!important}" +
    "@media print{tr.sm-xrow.sm-blank.cb-screen{display:none!important}}";
  (document.head || document.documentElement).appendChild(st);
  for (var r = N0 + 1; r <= MAX; r++) {
    var x = a.cloneNode(true), y = b.cloneNode(true), j = 0;
    x.cells[0].textContent = String(r);
    [x, y].forEach(function (tr) {
      tr.classList.add("sm-xrow");
      tr.setAttribute("data-sm-row", String(r));
      tr.style.display = "none";
      [].forEach.call(tr.querySelectorAll("input"), function (inp) { inp.id = "smr" + r + "-" + (j++); inp.value = ""; });
    });
    body.appendChild(x); body.appendChild(y);
  }
  function pairs() {
    var all = body.querySelectorAll("tr.op-row"), out = [];
    for (var i = 0; i + 1 < all.length; i += 2)
      out.push({ r: i / 2 + 1, x: all[i], y: all[i + 1], name: all[i].querySelector("input.inp-left") });
    return out;
  }
  function has(p) {
    var full = false;
    [p.x, p.y].forEach(function (tr) {
      [].forEach.call(tr.querySelectorAll("input"), function (inp) { if (String(inp.value || "").trim()) full = true; });
      [].forEach.call(tr.querySelectorAll("[onclick]"), function (td) {
        var s = td.getAttribute("data-state");
        if (s != null && s !== "" && s !== "0") full = true;
      });
    });
    return full;
  }
  function named(p) { return !!(p.name && String(p.name.value || "").trim()); }
  function locked(inp) { return !inp || inp.readOnly || inp.hasAttribute("data-cb-lock"); }
  function fit(inp) {                        // as the operator list does (a hidden box cannot be measured)
    if (!inp) return;
    inp.style.fontSize = "";
    var fs = parseFloat(getComputedStyle(inp).fontSize) || 11;
    while (inp.value && inp.scrollWidth > inp.clientWidth + 1 && fs > 8) { fs -= 0.5; inp.style.fontSize = fs + "px"; }
  }
  var timer = null;
  function update() {
    timer = null;
    var ps = pairs(), last = N0;
    ps.forEach(function (p) {
      if (p.r > N0 && (has(p) || p.x.contains(document.activeElement) || p.y.contains(document.activeElement))) last = p.r;
    });
    var shown = last;
    if (shown < ps.length && ps.slice(0, shown).every(named) && !locked(ps[shown - 1].name)) shown++;
    ps.forEach(function (p) {                 // the blank row is screen-only: not in Save PDF / Print (cb-screen)
      if (p.r <= N0) return;
      var on = p.r <= last, blank = p.r === shown && shown > last;
      var was = p.x.style.display !== "none" || p.x.classList.contains("sm-blank");
      [p.x, p.y].forEach(function (tr) {
        tr.style.display = on ? "" : "none";
        tr.classList.toggle("sm-blank", blank);
        tr.classList.toggle("cb-screen", blank);
      });
      if ((on || blank) && !was) fit(p.name);
    });
    document.documentElement.setAttribute("data-sm-rows", String(shown));
  }
  function soon() { if (!timer) timer = setTimeout(update, 0); }
  document.addEventListener("input", soon, true);
  document.addEventListener("change", soon, true);
  window.addEventListener("message", function () { setTimeout(soon, 0); });
  window.smRowsUpdate = update;
  update();
})();
</script>
""" % SM_ROWS_MAX
# 2026-12-23 (operator: "top right corner me ek button add kar de jisspe tap karne se 2nd wali skill matrix open ho jaye
# matalb 2 shift hai toh 2 skill matrix banegi ek line ki … jab skill matrix button pe click kare toh current shift ki open
# ho and us button pe tap kare to dusri wali shift ki open ho jaye"; chose "by crew" — the crews swap A / B every week):
# a Seat Slider / Recliner / Sub Assembly line has two Skill Matrices, one per crew.  The Control Board opens the sheet
# of the crew on shift now and posts smx {two, switch, sheet, sheets: {"1": {shift}, "2": {shift}}} in cb-data (MES:
# control_board_cells.sm_sheets_info).  The button in the sheet's top-right corner shows the other crew's shift this
# week ("Shift B ›") and asks for that sheet ("cb-sm-sheet").  Screen only (no-print: not printed, not in Save PDF);
# no onclick attribute and no input, so the auto-save never keys it and no saved key moves.
SM_CREW = r"""
<style>
.sm-crew{position:absolute;top:8px;right:10px;z-index:40;background:#eaf1f8;color:#12395f;border:1px solid #9fb8d3;
  border-radius:8px;padding:6px 14px;font:700 15px/1.2 Arial,Helvetica,sans-serif;cursor:pointer;white-space:nowrap;
  box-shadow:0 1px 3px rgba(15,23,42,.18)}
.sm-crew:hover{background:#dbe7f3}
.sm-crew:active{transform:translateY(1px)}
@media print{.sm-crew{display:none!important}}
</style>
<script>
(function () {
  var host = document.querySelector(".page-container");
  if (!host) return;
  if (getComputedStyle(host).position === "static") host.style.position = "relative";
  var b = document.createElement("button"), want = 0;
  b.type = "button"; b.className = "sm-crew no-print"; b.setAttribute("data-sm-crew", ""); b.style.display = "none";
  host.appendChild(b);
  b.addEventListener("click", function () {
    if (!want) return;
    try { window.parent.postMessage({ type: "cb-sm-sheet", sheet: want }, "*"); } catch (x) {}
  });
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent || d.type !== "cb-data") return;
    var x = d.smx || null, no = x && x.sheet === 2 ? 2 : 1;
    window.cbTitleExtra = x && x.two ? "Sheet " + no : "";
    if (!x || !x.two || !x.switch) { b.style.display = "none"; want = 0; return; }
    want = no === 2 ? 1 : 2;
    var sh = String((x.sheets && x.sheets[String(want)] && x.sheets[String(want)].shift) || "");
    b.textContent = (sh ? "Shift " + sh : "Sheet " + want) + " \u203a";
    b.title = sh ? "Open the Skill Matrix of the crew on " + sh + " shift this week" : "Open the other crew's Skill Matrix";
    b.setAttribute("data-sm-crew", String(want));
    b.style.display = "";
  });
})();
</script>
"""
EXTRA["skill-matrix.html"] = SM_ROWS + _SM_SEL + SM_SCRIPT + SM_FETCH + SM_LAYOUT + SM_PLAN + SM_CREW + CELLS_SCRIPT
for _f in ("track-record-sheet.html", "operator-status.html", "5s-daily-check-sheet.html", "std-work-monitoring-check-sheet.html",
           "std-work-monitoring-check-sheet-rec.html", "defect-recording-sheet.html", "defect-recording-sheet-recliner.html",
           "4m-change-control-sheet.html", "skill-matrix.html"):
    EXTRA[_f] += SIGN_DEL                      # 2026-12-18: the admin's × on a sign


# ── 2026-12-23 (operator): OITS - Open Issues Tracking Sheet (Sheet 14, Back side) ─────────────────────────────────────
# "control board page par oits farmat pe assign kar de and required dropdown bhi laga dena jahan manual typing hai wahaan
# all capital font honge"; a NEW sheet each month per line (LINE NAME / MONTH boxes added to the header for that), names
# from the MES logins, a month's copy goes to Historical Data only when every issue on it is closed, reminder pop-up on
# the Control Board and the Supervisor page (routers/control_board_cells.py OITS_*, cb_history.build_oits, OitsReminder.jsx).
#  - rows: 11 as printed + up to OITS_ROWS_MAX ("+ Add Row" shows the next one; a row with an entry always shows).  Every
#    box has an id "o<row>-<field>" so the auto-save keys never move (CELLS_SCRIPT "#o3-is").
#  - dropdowns (a list opens on tap, with "Use typed text"): LINE = the zone's lines, PROCESS = that line's processes,
#    Raised / Observed By + Person in charge = MES logins.  Dates: a calendar, DD-MM-YYYY (Date Opened / Closed not in the
#    future).  Status: tap Red -> Yellow -> Green -> blank (kept in a hidden box "o<row>-st", so it is saved).
#  - typing in CAPITALS.  Typing an ISSUE fills an empty LINE (the sheet's line) and Date Opened (today); GREEN fills an
#    empty Date Closed (today).  All can be changed.
#  - an earlier month that still has open issues: only those rows can be updated (cbDateOf "X" for the others).
SHEETS["14_oits.html"] = "oits.html"
NO_LOGO_BOX.add("oits.html")
PRINT_BTN_A3P = '<button class="primary" onclick="window.print()">Print / Save PDF (A3)</button>'
OITS_ROWS_MAX = 40
SHEET_FIXES["oits.html"] = [
    ('<td colspan="10" class="company-title">TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</td>',
     '<td colspan="7" class="company-title">TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</td>'
     '<td class="oits-hl">LINE NAME:-</td><td colspan="2" class="oits-hvc"><input type="text" class="oits-hv"></td>'),
    ('<td colspan="10" class="sheet-title">Open Issues Tracking Sheet (OITS)</td>',
     '<td colspan="7" class="sheet-title">Open Issues Tracking Sheet (OITS)</td>'
     '<td class="oits-hl">MONTH:-</td><td colspan="2" class="oits-hvc"><input type="text" class="oits-hv"></td>'),
    ('<button onclick="addRow()">+ Add Row</button>', '<button type="button" class="oits-add" onclick="oitsAddRow()">+ Add Row</button>'),
    ('<button onclick="location.reload()">Clear Data</button>', ''),
]
OITS_ROWS = r"""<script>
/* MES Control Board OITS (2026-12-23): the rows, each box with its own id (o<row>-<field>) for the auto-save. */
(function () {
  var MAX = __MAX__, SHOW = 11, body = document.getElementById("oitsBody");
  function ta(id, cls, pk) { return '<td><textarea class="txt ' + cls + '" id="' + id + '"' + (pk ? ' data-pk="' + pk + '"' : "") +
    ' spellcheck="false"></textarea></td>'; }
  function dt(id, k) { return '<td><input type="text" class="inp oits-dt" data-dt="' + k + '" id="' + id + '" autocomplete="off"></td>'; }
  for (var r = 1; r <= MAX; r++) {
    var p = "o" + r + "-", tr = document.createElement("tr");
    tr.className = "data-row oits-row" + (r > SHOW ? " oits-hide" : "");
    tr.setAttribute("data-r", r);
    tr.innerHTML = '<td class="oits-no">' + r + "</td>" +
      ta(p + "ln", "txt-center oits-pk", "line") + ta(p + "pr", "txt-center oits-pk", "proc") +
      ta(p + "is", "oits-tx") + ta(p + "ac", "oits-tx") + ta(p + "rb", "txt-center oits-pk", "person") +
      dt(p + "do", "do") + ta(p + "cm", "oits-tx") +
      '<td class="status-cell oits-st" data-state="0"><input type="text" class="oits-stv" id="' + p + 'st" tabindex="-1">' +
      '<span class="oits-stt"></span></td>' +
      dt(p + "dc", "dc") + ta(p + "pc", "txt-center oits-pk", "person") + dt(p + "dd", "dd");
    body.appendChild(tr);
  }
})();
</script>""".replace("__MAX__", str(OITS_ROWS_MAX))
SHEET_RE_FIXES["oits.html"] = [
    (r'<svg viewBox="0 0 110 52"[\s\S]*?</svg>', LOGO_HTML),
    (r'<script>\s*const statusStates[\s\S]*?</script>', OITS_ROWS),
]
OITS_SCRIPT = r"""
<style>
  .oits-hl { font-size: 11px; font-weight: bold; white-space: nowrap; padding: 2px 3px; }
  .oits-hvc { padding: 2px 4px; }
  .oits-hv { width: 100%; border: none; font: inherit; font-size: 13px; font-weight: bold; text-align: center; }
  .oits-row.oits-hide { display: none; }
  .oits-no { font-weight: bold; font-size: 13px; }
  .oits-row textarea, .oits-row input { text-transform: uppercase; }
  .oits-row .oits-dt { font-size: 12px; cursor: pointer; }
  .oits-row .oits-pk { cursor: pointer; }
  .oits-row [data-cb-lock] { cursor: not-allowed; }
  .oits-stv { display: none; }
  .oits-st .oits-stt { pointer-events: none; }
  .oits-pk::placeholder, .oits-dt::placeholder { color: #94a3b8; font-style: italic; text-transform: none; opacity: 1; }
  .oits-pk[data-cb-lock]::placeholder, .oits-dt[data-cb-lock]::placeholder, .oits-pk[readonly]::placeholder,
  .oits-dt[readonly]::placeholder { color: transparent; }
  @media print { .oits-pk::placeholder, .oits-dt::placeholder { color: transparent !important; } .oits-add { display: none; } }
  .oits-pick { position: fixed; left: 0; top: 0; right: 0; bottom: 0; z-index: 99999; background: rgba(15,23,42,.45);
    display: flex; align-items: flex-start; justify-content: center; padding-top: 5vh; font-family: Arial, Helvetica, sans-serif; }
  .oits-box { background: #fff; color: #0f172a; border-radius: 10px; width: 440px; max-width: 92vw; max-height: 84vh;
    display: flex; flex-direction: column; box-shadow: 0 14px 44px rgba(0,0,0,.35); overflow: hidden; }
  .oits-hd { padding: 12px 14px 8px; font-size: 15px; font-weight: 700; }
  .oits-hd small { display: block; font-size: 12px; font-weight: 400; color: #64748b; margin-top: 2px; }
  .oits-q { margin: 0 14px 8px; padding: 9px 11px; font-size: 15px; border: 1px solid #cbd5e1; border-radius: 8px; outline: none;
    text-transform: uppercase; }
  .oits-ls { overflow-y: auto; border-top: 1px solid #e2e8f0; flex: 1; min-height: 120px; }
  .oits-it { display: flex; justify-content: space-between; gap: 10px; width: 100%; text-align: left; padding: 10px 14px; border: 0;
    border-bottom: 1px solid #f1f5f9; background: #fff; font-size: 14px; cursor: pointer; color: #0f172a; font-family: inherit; }
  .oits-it:hover, .oits-it:focus { background: #eff6ff; }
  .oits-it span { color: #64748b; font-size: 12px; white-space: nowrap; }
  .oits-it.oits-cur { background: #dbeafe; font-weight: 700; }
  .oits-ft { display: flex; justify-content: space-between; gap: 8px; padding: 10px 14px; border-top: 1px solid #e2e8f0; }
  .oits-ft button { padding: 8px 14px; border-radius: 8px; font-size: 14px; cursor: pointer; border: 1px solid #cbd5e1;
    background: #fff; color: #334155; font-family: inherit; }
  .oits-ft .oits-clr { color: #c30010; border-color: #fca5a5; }
  .oits-none { padding: 14px; color: #64748b; font-size: 13px; }
  .oits-grp { padding: 6px 14px; font-size: 11px; font-weight: 700; color: #64748b; background: #f8fafc; letter-spacing: .04em; }
  .oits-cal { padding: 4px 14px 10px; }
  .oits-cal-hd { display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px; font-weight: 700; font-size: 15px; }
  .oits-cal-hd button { border: 1px solid #cbd5e1; background: #fff; border-radius: 8px; width: 38px; height: 34px; font-size: 18px;
    cursor: pointer; }
  .oits-cal-hd button:disabled { opacity: .35; cursor: default; }
  .oits-cal table { width: 100%; border-collapse: collapse; border: 0; table-layout: fixed; }
  .oits-cal th { border: 0; font-size: 12px; color: #64748b; padding: 4px 0; background: none; height: auto; }
  .oits-cal td { border: 0; padding: 2px; height: auto; }
  .oits-cal td button { width: 100%; height: 36px; border: 1px solid #e2e8f0; border-radius: 8px; background: #fff; font-size: 14px;
    cursor: pointer; color: #0f172a; font-family: inherit; }
  .oits-cal td button.oits-cur { background: #2563eb; color: #fff; border-color: #2563eb; font-weight: 700; }
  .oits-cal td button.oits-tdy { border-color: #2563eb; }
  .oits-cal td button:disabled { color: #cbd5e1; background: #f8fafc; cursor: default; }
</style>
<script>
/* MES Control Board OITS (2026-12-23): dropdowns, calendar, capitals, status, rows; see install_sheets.py. */
(function () {
  var MAX = __MAX__, SHOW = 11;
  var info = null, saved = {}, canSave = false, scope = "", adminOn = false, extra = 0, ov = null;
  var STS = ["", "RED", "YELLOW", "GREEN"], CLS = { RED: "status-red", YELLOW: "status-yellow", GREEN: "status-green" };
  var MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  function rowOf(el) { var tr = el && el.closest ? el.closest("tr.oits-row") : null; return tr ? +tr.getAttribute("data-r") : 0; }
  function box(r, f) { return document.getElementById("o" + r + "-" + f); }
  function locked(el) { return !el || el.readOnly || el.hasAttribute("data-cb-lock"); }
  function say(t, bad) { try { parent.postMessage({ type: "cb-cells-status", text: t, state: bad ? "error" : "done" }, "*"); } catch (x) {} }
  function setVal(el, v) {
    if (!el || el.value === v) return;
    el.value = v;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function dmy(d) { return two(d.getDate()) + "-" + two(d.getMonth() + 1) + "-" + d.getFullYear(); }
  function parseDmy(s) {
    var m = /^(\d{2})-(\d{2})-(\d{4})$/.exec(String(s || "").trim());
    if (!m) return null;
    var d = new Date(+m[3], +m[2] - 1, +m[1]);
    return d.getMonth() === +m[2] - 1 ? d : null;
  }
  function today() {
    var s = info && /^\d{4}-\d{2}-\d{2}$/.test(info.now || "") ? info.now : "";
    if (s) return new Date(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10));
    var d = new Date(); return new Date(d.getFullYear(), d.getMonth(), d.getDate());
  }
  function sheetLine() {
    var s = document.querySelector("select.cb-sel");
    if (info && info.line_name) return info.line_name;
    return s && s.value && s.options[s.selectedIndex] ? String(s.options[s.selectedIndex].text).toUpperCase() : "";
  }
  // a box keeps its text in capitals (the caret stays where it was)
  document.addEventListener("input", function (e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("tr.oits-row") || !/^(INPUT|TEXTAREA)$/.test(t.tagName)) return;
    var v = t.value, u = v.toUpperCase();
    if (v !== u) {
      var a = t.selectionStart, b = t.selectionEnd;
      t.value = u;
      try { if (document.activeElement === t) t.setSelectionRange(a, b); } catch (x) {}
    }
    if (t.classList.contains("oits-stv")) paint(t);
    if (/-is$/.test(t.id) && t.value.trim() && !locked(t) && canSave && e.isTrusted) autoFill(rowOf(t));
    showRows();
  }, false);
  function autoFill(r) {
    var ln = box(r, "ln"), dop = box(r, "do");
    if (ln && !ln.value.trim() && !locked(ln) && sheetLine()) setVal(ln, sheetLine());
    if (dop && !dop.value.trim() && !locked(dop)) setVal(dop, dmy(today()));
  }
  // status: Red -> Yellow -> Green -> blank, kept in the hidden box o<row>-st
  function paint(inp) {
    var td = inp.parentNode, v = String(inp.value || "").trim().toUpperCase(), i = STS.indexOf(v);
    if (i < 0) i = 0;
    td.className = "status-cell oits-st" + (CLS[STS[i]] ? " " + CLS[STS[i]] : "");
    td.setAttribute("data-state", i);
    td.querySelector(".oits-stt").textContent = STS[i];
  }
  document.addEventListener("click", function (e) {
    var td = e.target && e.target.closest ? e.target.closest("td.oits-st") : null;
    if (!td) return;
    var inp = td.querySelector(".oits-stv");
    if (locked(inp)) { say(inp.getAttribute("data-cb-lock") || "Read-only", true); return; }
    var i = STS.indexOf(String(inp.value || "").trim().toUpperCase());
    var nv = STS[((i < 0 ? 0 : i) + 1) % STS.length];
    setVal(inp, nv);
    var r = rowOf(td), dc = box(r, "dc");
    if (nv === "GREEN" && dc && !dc.value.trim() && !locked(dc)) setVal(dc, dmy(today()));
  });
  // rows: the 11 printed + every row with an entry + the ones "+ Add Row" opened
  function hasVal(r) {
    var tr = document.querySelector('tr.oits-row[data-r="' + r + '"]');
    if (!tr) return false;
    return [].some.call(tr.querySelectorAll("textarea, input"), function (x) { return String(x.value || "").trim() !== ""; });
  }
  function showRows() {
    var last = SHOW;
    for (var r = MAX; r > SHOW; r--) if (hasVal(r)) { last = Math.max(last, r); break; }
    last = Math.min(MAX, Math.max(last, SHOW + extra));
    [].forEach.call(document.querySelectorAll("tr.oits-row"), function (tr) {
      tr.classList.toggle("oits-hide", +tr.getAttribute("data-r") > last);
    });
  }
  function closedOrPast() { return !!(info && (info.past || info.future)); }
  window.oitsAddRow = function () {
    if (!canSave) { say(scope ? "Read-only" : "Pick a line first", true); return; }
    if (closedOrPast() && !adminOn) { say("New issues go on " + ((info && info.month_text) || "this month") + "'s sheet", true); return; }
    var shown = document.querySelectorAll("tr.oits-row:not(.oits-hide)").length;
    if (shown >= MAX) { say("Up to " + MAX + " issues on one sheet", true); return; }
    extra = shown - SHOW + 1;
    showRows();
    var tr = document.querySelector('tr.oits-row[data-r="' + (shown + 1) + '"]');
    if (tr) try { tr.scrollIntoView({ block: "center" }); } catch (x) {}
  };
  // an earlier month: only its saved issues can be updated (the auto-save locks the other rows' boxes)
  window.cbDateOf = function (el) {
    var r = rowOf(el);
    if (!r || !info || !info.past || adminOn) return "";
    return String(saved["#o" + r + "-is"] || "").trim() ? "" : "X";
  };
  // the lists
  function closeOv() { if (ov && ov.parentNode) ov.parentNode.removeChild(ov); ov = null; }
  function overlay(title, sub) {
    closeOv();
    var z = parseFloat(document.documentElement.style.zoom) || 1;
    ov = document.createElement("div");
    ov.className = "oits-pick no-print cb-tip";
    if (z !== 1) ov.style.zoom = String(1 / z);          // the sheet zooms itself to fit: the list stays full size
    ov.innerHTML = '<div class="oits-box" role="dialog"><div class="oits-hd"></div></div>';
    var b = ov.firstChild, hd = b.firstChild;
    hd.textContent = title;
    var sm = document.createElement("small"); sm.textContent = sub || ""; hd.appendChild(sm);
    ov.addEventListener("click", function (e) { if (e.target === ov) closeOv(); });
    ov.addEventListener("keydown", function (e) { if (e.key === "Escape") closeOv(); });
    document.body.appendChild(ov);
    return b;
  }
  function footer(b, el) {
    var ft = document.createElement("div"); ft.className = "oits-ft";
    ft.innerHTML = '<button type="button" class="oits-clr">Clear</button><button type="button" class="oits-x">Close</button>';
    ft.querySelector(".oits-clr").addEventListener("click", function () { setVal(el, ""); closeOv(); });
    ft.querySelector(".oits-x").addEventListener("click", closeOv);
    b.appendChild(ft);
  }
  var TITLE = { line: "LINE", proc: "PROCESS", person: "" };
  function openList(el) {
    var r = rowOf(el), kind = el.getAttribute("data-pk"), items = [], sub = "", cur = String(el.value || "").trim().toUpperCase();
    if (kind === "line") { items = ((info && info.lines) || []).map(function (n) { return { n: n }; }); sub = "The zone's lines"; }
    else if (kind === "proc") {
      var ln = String((box(r, "ln") || {}).value || "").trim().toUpperCase() || sheetLine(), pr = (info && info.procs) || {};
      items = (pr[ln] || []).map(function (n) { return { n: n }; });
      sub = (ln || "This line") + " · processes from Machine Master";
      if (!items.length) { sub = (ln || "This line") + " · no processes in Machine Master: type it"; }
    } else {
      items = ((info && info.people) || []).map(function (p) { return { n: p.n, s: p.r, z: p.z }; });
      sub = "MES logins";
    }
    var title = (kind === "person" ? (/-rb$/.test(el.id) ? "Raised / Observed By" : "Person in charge") : TITLE[kind]) + " - row " + r;
    var b = overlay(title, sub);
    var q = document.createElement("input");
    q.className = "oits-q"; q.type = "search"; q.placeholder = "Search or type"; q.autocomplete = "off";
    b.appendChild(q);
    var ls = document.createElement("div"); ls.className = "oits-ls"; b.appendChild(ls);
    footer(b, el);
    function render() {
      var t = q.value.trim().toUpperCase(), shown = 0, grp = null;
      ls.innerHTML = "";
      if (t && !items.some(function (o) { return o.n === t; })) {
        var u = document.createElement("button");
        u.type = "button"; u.className = "oits-it"; u.textContent = "Use “" + t + "” (typed)";
        u.addEventListener("click", function () { setVal(el, t); closeOv(); });
        ls.appendChild(u);
      }
      items.forEach(function (o) {
        if (t && o.n.indexOf(t) < 0 && String(o.s || "").toUpperCase().indexOf(t) < 0) return;
        if (kind === "person") {
          var g = o.z ? "THIS ZONE" : "OTHERS";
          if (g !== grp) { grp = g; var h = document.createElement("div"); h.className = "oits-grp"; h.textContent = g; ls.appendChild(h); }
        }
        var it = document.createElement("button");
        it.type = "button"; it.className = "oits-it" + (o.n === cur ? " oits-cur" : "");
        var a = document.createElement("b"); a.style.fontWeight = "inherit"; a.textContent = o.n; it.appendChild(a);
        if (o.s) { var c = document.createElement("span"); c.textContent = o.s; it.appendChild(c); }
        it.addEventListener("click", function () { setVal(el, o.n); closeOv(); });
        ls.appendChild(it); shown++;
      });
      if (!shown && !t) {
        var nn = document.createElement("div"); nn.className = "oits-none";
        nn.textContent = info ? "Nothing in the list: type it in the box above." : "The list is not loaded yet.";
        ls.appendChild(nn);
      }
    }
    q.addEventListener("input", function () { var a = q.selectionStart; q.value = q.value.toUpperCase(); try { q.setSelectionRange(a, a); } catch (x) {} render(); });
    q.addEventListener("keydown", function (e) {
      if (e.key !== "Enter") return;
      e.preventDefault();
      var f = ls.querySelector(".oits-it"); if (f) f.click();
    });
    render();
    try { q.focus({ preventScroll: true }); } catch (x) { q.focus(); }
  }
  function openCal(el) {
    var r = rowOf(el), k = el.getAttribute("data-dt"), now = today(), dop = parseDmy((box(r, "do") || {}).value);
    var sel = parseDmy(el.value), view = sel || (k === "dd" && dop && dop > now ? dop : now);
    var vy = view.getFullYear(), vm = view.getMonth();
    var min = (k === "dc" || k === "dd") ? dop : null, max = (k === "do" || k === "dc") ? now : null;
    var b = overlay(({ "do": "Date Opened", dc: "Date Closed", dd: "Due Date" })[k] + " - row " + r,
                    k === "dd" ? "Not before Date Opened" : k === "dc" ? "Not before Date Opened, not after today" : "Not after today");
    var cal = document.createElement("div"); cal.className = "oits-cal"; b.appendChild(cal);
    var ft = document.createElement("div"); ft.className = "oits-ft";
    ft.innerHTML = '<button type="button" class="oits-clr">Clear</button><span style="display:flex;gap:8px"><button type="button" ' +
      'class="oits-tdb">Today</button><button type="button" class="oits-x">Close</button></span>';
    ft.querySelector(".oits-clr").addEventListener("click", function () { setVal(el, ""); closeOv(); });
    ft.querySelector(".oits-x").addEventListener("click", closeOv);
    var tb = ft.querySelector(".oits-tdb");
    if ((min && now < min) || (max && now > max)) tb.disabled = true;
    tb.addEventListener("click", function () { setVal(el, dmy(now)); closeOv(); });
    b.appendChild(ft);
    function ok(d) { return !(min && d < min) && !(max && d > max); }
    function draw() {
      var first = new Date(vy, vm, 1), days = new Date(vy, vm + 1, 0).getDate(), lead = (first.getDay() + 6) % 7;
      var h = '<div class="oits-cal-hd"><button type="button" data-m="-1">‹</button><span>' + MON[vm] + " " + vy +
        '</span><button type="button" data-m="1">›</button></div><table><tr><th>Mo</th><th>Tu</th><th>We</th><th>Th</th><th>Fr</th>' +
        "<th>Sa</th><th>Su</th></tr><tr>";
      for (var i = 0; i < lead; i++) h += "<td></td>";
      for (var d = 1; d <= days; d++) {
        var dd = new Date(vy, vm, d), c = (sel && +dd === +sel ? "oits-cur" : "") + (+dd === +now ? " oits-tdy" : "");
        h += '<td><button type="button" data-d="' + d + '" class="' + c + '"' + (ok(dd) ? "" : " disabled") + ">" + d + "</button></td>";
        if ((lead + d) % 7 === 0 && d < days) h += "</tr><tr>";
      }
      cal.innerHTML = h + "</tr></table>";
      var nx = cal.querySelector('[data-m="1"]'), pv = cal.querySelector('[data-m="-1"]');
      if (max && (vy > max.getFullYear() || (vy === max.getFullYear() && vm >= max.getMonth()))) nx.disabled = true;
      if (min && (vy < min.getFullYear() || (vy === min.getFullYear() && vm <= min.getMonth()))) pv.disabled = true;
      [nx, pv].forEach(function (bt) { bt.addEventListener("click", function () {
        vm += +bt.getAttribute("data-m"); if (vm < 0) { vm = 11; vy--; } if (vm > 11) { vm = 0; vy++; } draw(); }); });
      [].forEach.call(cal.querySelectorAll("button[data-d]"), function (bt) {
        bt.addEventListener("click", function () { setVal(el, dmy(new Date(vy, vm, +bt.getAttribute("data-d")))); closeOv(); });
      });
    }
    draw();
  }
  function bindPick(el, fn) {
    el.setAttribute("inputmode", "none");           // no on-screen keyboard: the list / calendar opens instead
    el.addEventListener("click", function (e) {
      if (locked(el)) return;                       // locked: the auto-save says why
      e.preventDefault(); el.blur(); fn(el);
    });
    el.addEventListener("keydown", function (e) {
      if (e.key === "Tab") return;
      e.preventDefault();
      if (!locked(el) && (e.key === "Enter" || e.key === " " || e.key === "ArrowDown")) fn(el);
    });
    el.addEventListener("paste", function (e) { e.preventDefault(); });
  }
  [].forEach.call(document.querySelectorAll("tr.oits-row .oits-pk"), function (el) {
    el.placeholder = "Tap to pick"; bindPick(el, openList);
  });
  [].forEach.call(document.querySelectorAll("tr.oits-row .oits-dt"), function (el) {
    el.placeholder = "DD-MM-YYYY"; bindPick(el, openCal);
  });
  function note() {
    if (typeof window.cbNote !== "function") return;
    if (!info) { window.cbNote(""); return; }
    if (info.closed) window.cbNote("Every issue closed: saved in Historical Data → OITS (view only)");
    else if (info.past) window.cbNote("Earlier month: update its open issues here; new issues go on " + info.month_text + "'s sheet");
    else if (info.future) window.cbNote("A later month: nothing can be entered yet");
    else window.cbNote(info.open_issues ? "Open issues: " + info.open_issues : "");
  }
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || e.source !== window.parent || d.type !== "cb-cells") return;
    var sc = String(d.scope || "");
    if (sc !== scope) { extra = 0; closeOv(); }        // another sheet: an open list closes (a save echo keeps it)
    scope = sc; canSave = !!d.canSave; adminOn = !!d.admin;
    saved = d.cells || {};
    info = d.info && d.info.oits ? d.info : null;     // a saved copy: no lists (read-only)
    setTimeout(function () {                        // after the auto-save has put the saved entries in
      [].forEach.call(document.querySelectorAll(".oits-stv"), paint);
      showRows(); note();
    }, 0);
  });
})();
</script>
""".replace("__MAX__", str(OITS_ROWS_MAX))
EXTRA["oits.html"] = OITS_SCRIPT + _sel("OITS") + CELLS_SCRIPT


def main(src_dir, dst_dir):
    for src, dst in SHEETS.items():
        with open(os.path.join(src_dir, src), encoding="utf-8") as f:
            html = f.read()
        html, n = LOGO_BOX.subn(lambda m: LOGO_HTML, html)
        want = 0 if dst in NO_LOGO_BOX else 1
        if n != want:
            raise SystemExit("%s: expected %d logo box, found %d" % (src, want, n))
        if html.count(PRINT_BTN) == 1:
            html = html.replace(PRINT_BTN, PDF_BTNS)
        elif html.count(PRINT_BTN_ALT) == 1:
            html = html.replace(PRINT_BTN_ALT, PDF_BTNS_ALT)
        elif html.count(PRINT_BTN_A3) == 1:
            html = html.replace(PRINT_BTN_A3, PDF_BTNS_ALT)
        elif html.count(PRINT_BTN_A3P) == 1:          # 2026-12-23: OITS (class="primary", A3)
            html = html.replace(PRINT_BTN_A3P, PDF_BTNS)
        else:
            raise SystemExit("%s: expected 1 print button" % src)
        for old, new in SHEET_FIXES.get(dst, []):
            if html.count(old) != 1:
                raise SystemExit("%s: expected 1 of %r, found %d" % (src, old, html.count(old)))
            html = html.replace(old, new)
        for rx, new in SHEET_RE_FIXES.get(dst, []):
            html, n = re.subn(rx, lambda m, new=new: new, html, count=0)
            if n != 1:
                raise SystemExit("%s: expected 1 match of %r, found %d" % (src, rx[:60], n))
        html = apply_blocks(dst, html, src)
        if MARK not in html:
            add = ('\n<script src="cb-pdf.js?v=%s"></script>\n' % pdf_scripts()[2]) + ZOOM_SCRIPT + EXTRA.get(dst, "")
            i = html.lower().rfind("</body>")
            html = (html[:i] + add + html[i:]) if i >= 0 else (html + add)
        with open(os.path.join(dst_dir, dst), "w", encoding="utf-8") as f:
            f.write(html)
        print("installed", dst)
    side, render, _v = pdf_scripts()
    for js_name, js in zip(PDF_JS, (side, render)):
        with open(os.path.join(dst_dir, js_name), "w", encoding="utf-8") as f:
            f.write(js)
        print("installed", js_name)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

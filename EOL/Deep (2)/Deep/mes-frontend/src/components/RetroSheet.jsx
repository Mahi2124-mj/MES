/**
 * RETROACTIVE CHECK — the back side of the breakdown slip (2026-11-19).
 * The operator's pink sheet "VERIFICATION REPORT AFTER UNEXPECTED 4 M CHANGE
 * (RETROACTIVE CHECK)" (Control_Board_Docs/10_retro.html), same 12 columns
 * (5 / 17 / 6×9 / 24 %), as React fields so it is saved with its slip
 * (/api/bd-retro) and drawn as page 2 of the slip PDF.
 *
 * data = { product, line, date, process, shift, change:{tool_bd, power_air, op_leave},
 *          change_detail, rows:[{sn, spec, b:[3], a:[3], e:[3], remarks}] ×11,
 *          result / inspected / approved / qa: {b, a, e, remarks} }
 * Quality's row (Sign (QA)) is written by the server when Quality signs.
 * 19-Nov evening (operator): `locked` = the fields the slip filled (product,
 * line, date, process, shift, change detail = "Action taken on problem", the
 * M/C B/D mark) — shown, never editable.  S.N. runs 1-11 from the first row.
 * 25-Nov (operator): SPEC rows filled from Admin → Standard Data → Retro for the
 * slip's machine come locked as rows.<i>.spec — shown, never editable.
 * 25-Nov (later): a SPEC wraps onto two lines and shrinks to fit (8 px floor);
 * RESULT CONFIRMATION STATUS Before / After = an OK / NG pick, open once every
 * SPEC row has all six OBSERVATION (CHANGE) boxes; INSPECTED BY (line leader,
 * ✍ Sign) and APPROVED BY (in-charge, ✓ Approve) show the sign — written by the
 * server only (/api/bd-retro), never typed.
 * 28-Nov (operator): a SPEC that is a measured value ("AIR PRESSURE : 0.4 ~ 0.45 MPA")
 * opens with "-" in its three BEFORE UNEXPECTED CHANGE boxes (filled by the server);
 * every other SPEC row (a visual check) is picked OK / NG in its BEFORE and AFTER
 * boxes (operator, same day: "after wale me bhi"; the picked text stays black).
 * A measured-value row takes numbers only in its BEFORE / AFTER / END boxes ("jin parameter
 * me numeric values required hai unme text input nahi hona chahiye"): digits, one ".", a "-".
 */
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { usePanelFit } from "../utils/panelFit";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";

const rtT = (v) => String(v ?? "").trim();
// every SPEC row has all six OBSERVATION (CHANGE) boxes (Before ×3, After ×3) — same rule as the API
function retroObsComplete(d) {
  const rows = ((d && d.rows) || []).filter((r) => rtT(r.spec));
  return rows.length > 0 && rows.every((r) => ["b", "a"].every((g) => [0, 1, 2].every((j) => rtT((r[g] || [])[j]))));
}

// 2026-11-28 (operator): "jin parameter ke spec numeric values me hai jaise air pressure: 0.4-0.45 MPa
// BEFORE UNEXPECTED CHANGE me by default - rahega aur baki parameter ke ok,ng ka pop-up de de" — and later
// "Ok/ng pop-up after wale me bhi laga de aur select karne ke baad text colour black hi rahega": the OK / NG
// pick is in BEFORE and AFTER of a visual-check row, shown in black like the typed boxes.
// A measured-value SPEC = a number with a unit, a range or a tolerance after the first ':'
// ("0.4 ~ 0.45 MPA", "34.8 ± 0.5", "10 L/MIN. - MIN."); a GO / NO GO gauge is a visual check.
// Same test as routers/bd_retro.py _num_spec (the server puts the "-"): keep the two alike.
// No look-behind: old panel WebViews cannot parse it.
const RT_NUM = "[\u00d8O]?[0-9]+(?:\\.[0-9]+)?|[\u00d8O]?\\.[0-9]+";
const RT_UNIT = "(?:MPA|KPA|BAR|PSI|KGF?|KG/CM|GRAMS?|GMS?|MM|CM|MTRS?|METERS?|M/MIN|L/MIN|LTRS?|LITERS?|LITRES?"
  + "|LPM|KN|N|NM|KA|AMPS?|A|V|VOLTS?|CYCLES?|SECS?|SECONDS?|MINS?|MINUTES?|MAX|MIN|\u00b0|DEG|%)";
const RX_UNIT = new RegExp("(?:^|[^A-Z0-9])(?:" + RT_NUM + ")\\s*" + RT_UNIT + "(?![A-Z])");
const RX_RANGE = /(?:^|[^A-Z])[0-9]+(?:\.[0-9]+)?\s*(?:~|\u00b1|\+\/-|-|\u2013|\(|\+|TO(?![A-Z]))\s*[-+(]?\s*[\u00d8O]?\.?[0-9]/;
const RX_START = /^\s*(?:DIA\.?\s*|\u00d8\s*|\/\/\s*\|?\s*)?[-+]?[0-9]+(?:\.[0-9]+)?(?![A-Z])/;
const RX_NOGO = /(?:^|[^A-Z])NO[ -]?GO(?![A-Z])/;
export function retroNumSpec(spec) {
  let s = rtT(spec).toUpperCase();
  const k = s.indexOf(":");
  if (k >= 0) s = s.slice(k + 1);
  s = s.trim();
  if (!s || RX_NOGO.test(s)) return false;
  return RX_UNIT.test(s) || RX_RANGE.test(s) || RX_START.test(s);
}
const DASH = "-";
// numbers only: digits, one decimal point (a comma becomes one), "-" in front (or alone = the default)
function rtNumOnly(v) {
  let s = String(v ?? "").replace(/,/g, ".").replace(/[^0-9.-]/g, "");
  const neg = s.charAt(0) === "-";
  s = s.replace(/-/g, "");
  const k = s.indexOf(".");
  if (k >= 0) s = s.slice(0, k + 1) + s.slice(k + 1).replace(/\./g, "");
  return (neg ? "-" : "") + s;
}
const RT_NUM_OK = /^-?[0-9]*\.?[0-9]*$/;

// 2026-12-21 (operator: "slider force usme mujhe actually 2 values input karni hai toh mai jaise hi ek value
// input karu toh auto slash lag jaye", e.g. 16.1/26.4): a SLIDER / SLIDING FORCE row takes two numbers
// "a/b" in its number boxes. The "/" comes by itself once the first value has one decimal digit (16.1 → 16.1/);
// a space, "-" or "/" puts it after a whole number (16 → 16/). Backspace over the "/" does not bring it back.
const RT_PAIR_SPEC = /^\s*SLID(?:ER|ING)\s+FORCE/i;
const rtPairSpec = (spec) => RT_PAIR_SPEC.test(rtT(spec));
const rtOneNum = (s) => {
  const k = s.indexOf(".");
  return k >= 0 ? s.slice(0, k + 1) + s.slice(k + 1).replace(/\./g, "") : s;
};
function rtPairOnly(v, prev) {
  const raw = String(v ?? "");
  if (raw.trim() === DASH) return DASH;                          // the BEFORE default
  let s = raw.replace(/,/g, ".").replace(/[\s\\|*+-]+/g, "/").replace(/[^0-9./]/g, "");
  if (!s.replace(/\//g, "")) return "";
  s = s.replace(/^\/+/, "");
  const k = s.indexOf("/");
  if (k >= 0) return rtOneNum(s.slice(0, k)) + "/" + rtOneNum(s.slice(k + 1).replace(/\//g, ""));
  s = rtOneNum(s);
  const grew = s.length > String(prev ?? "").length;
  return grew && /^[0-9]+\.[0-9]$/.test(s) ? s + "/" : s;
}
const RT_PAIR_OK = /^[0-9]*\.?[0-9]*(?:\/[0-9]*\.?[0-9]*)?$/;

// 2026-12-21 (operator, 2UA Recliner only: "sticker colour me drop-down me specification me jo likha hai uske
// popup aana chahiye"): on a TWO_UA_REC slip the STICKER COLOUR row's pick offers what its SPEC says
// ("RH:YELLOW, LH:WHITE" → RH: YELLOW / LH: WHITE) in place of OK / NG. Saved as the picked text.
const RT_2UA = /(?:^|[^A-Z0-9])(?:2UA|TWO[_\s-]?UA)/i;
function rtSpecPicks(spec) {
  const s = rtT(spec);
  const k = s.indexOf(":");
  if (k < 0 || s.slice(0, k).trim().toUpperCase().replace(/\s+/g, " ") !== "STICKER COLOUR") return null;
  const parts = s.slice(k + 1).split(/[,;]/).map((x) => x.trim().toUpperCase().replace(/\s*:\s*/g, ": ").replace(/\s+/g, " ")).filter(Boolean);
  return parts.length >= 2 ? parts : null;
}
const RT_SWATCH = { YELLOW: "#facc15", WHITE: "#ffffff", RED: "#ef4444", GREEN: "#22c55e", BLUE: "#60a5fa", BLACK: "#1f2937", ORANGE: "#fb923c", PINK: "#f9a8d4" };
const rtSwatch = (o) => { const m = /(YELLOW|WHITE|RED|GREEN|BLUE|BLACK|ORANGE|PINK)/.exec(o); return m ? RT_SWATCH[m[1]] : null; };

// SPEC text: two lines, then smaller (8 px floor — the panel WebView draws nothing smaller)
function SpecCell({ value, readOnly, auto, tip, onChange }) {
  const ref = useRef(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    let s = 12.5;
    el.style.height = "";                          // the two-line box (CSS) to fit in
    el.style.fontSize = s + "px";
    while (s > 8 && el.scrollHeight > el.clientHeight + 1) { s -= 0.5; el.style.fontSize = s + "px"; }
    // then only as tall as the text, so the cell centres a one-line SPEC
    el.style.height = "0px";
    el.style.height = Math.min(el.scrollHeight, 32) + "px";
  }, [value]);
  return (
    <textarea ref={ref} className={`rt-spec${auto ? " rt-auto" : ""}`} rows={2} value={value || ""} readOnly={readOnly}
              tabIndex={auto ? -1 : undefined} title={auto ? tip : (value || undefined)}
              onChange={(e) => onChange && onChange(e.target.value.toUpperCase().replace(/\n/g, " "))} />
  );
}

// OK / NG pick (RESULT CONFIRMATION STATUS Before / After)
function OkNg({ value, ready, editable, onPick, compact = false, plain = false, options = null }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const off = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    document.addEventListener("pointerdown", off, true);
    return () => document.removeEventListener("pointerdown", off, true);
  }, [open]);
  const v = rtT(value).toUpperCase();
  const can = editable && ready;
  return (
    <div ref={ref} className={`rt-okng${can ? " rt-click" : ""}`} onClick={() => can && setOpen((o) => !o)}
         title={editable && !ready ? "Fill all six OBSERVATION (CHANGE) boxes of every SPEC row first"
           : can ? (options ? "Tap to pick: " + options.join(" / ") : "Tap to pick OK or NG") : undefined}>
      {v ? (plain ? <span className={`rt-okv${options ? " rt-optv" : ""}`}>{v}</span> : <b className={v === "OK" ? "rt-ok" : v === "NG" ? "rt-ng" : ""}>{v}</b>)
         : editable ? <span className="rt-hint">{options ? "Tap: pick" : compact ? "OK / NG" : ready ? "Tap: OK / NG" : "Fill observations first"}</span> : null}
      {open && (
        <div className="rt-pop" onClick={(e) => e.stopPropagation()}>
          {options
            ? options.map((o) => (
                <button key={o} type="button" className="opt" style={rtSwatch(o) ? { background: rtSwatch(o) } : undefined}
                        onClick={() => { onPick(o); setOpen(false); }}>{o}</button>))
            : <>
                <button type="button" className="ok" onClick={() => { onPick("OK"); setOpen(false); }}>OK</button>
                <button type="button" className="ng" onClick={() => { onPick("NG"); setOpen(false); }}>NG</button>
              </>}
          {v && <button type="button" className="clr" onClick={() => { onPick(""); setOpen(false); }}>Clear</button>}
        </div>
      )}
    </div>
  );
}

// a stored sign (line leader / in-charge / Quality): 2026-11-26 (operator) "date and time hata de, name
// rakh le lekin extreme left me ... sign ko right me rakh taki sign sahi se dikhe" — the name alone at
// the left, the signature at the right, as tall as the row allows (a near-square sign was tiny)
const nameOf = (s) => String(s || "").split(" \u00b7 ")[0].trim();
const SIGNS = {};
function SignView({ v }) {
  const { token } = useAuth();
  const id = v && v.sign_id;
  const [, setGot] = useState(0);                   // re-render once the image is in the cache
  useEffect(() => {
    if (!id || SIGNS[id] !== undefined) return undefined;
    let alive = true;
    api.get(`/api/peff-approval/sign/${id}`, token)
      .then((r) => { SIGNS[id] = (r && r.image) || ""; if (alive) setGot((n) => n + 1); })
      .catch(() => { SIGNS[id] = ""; if (alive) setGot((n) => n + 1); });
    return () => { alive = false; };
  }, [id, token]);
  const img = id ? SIGNS[id] : "";
  // 2026-12-22 (operator: "only sign hi rakh name hata de agar kisi ka sign nahi hai us case me hi name aaye"):
  // the signature alone; the name only when there is no sign image
  if (img) return <div className="rt-signv rt-signv-img"><img src={img} alt="sign" /></div>;
  if (img === undefined) return <div className="rt-signv" />;          // sign still loading
  return <div className="rt-signv"><b>{nameOf(v.b)}</b></div>;
}

// 19-Nov: SPEC wider (17 → 25 %) so the spec text shows in full; the PDF uses the same split
const COLS = [4, 25, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 21.5];
// 21-Nov (operator, portrait panel 30.20 = 720 px wide): "screen pe fit nahi ho rha".
// The sheet is drawn at 960 px like the paper; in the LAN panel app on a narrower
// screen it is now zoomed down to the width available instead of running off the
// right edge (the website is unchanged).
const SHEET_W = 960;
const MIN_FIT = 0.5;

function In({ value, onChange, readOnly, left, bold, placeholder, auto, tip, dash, num, pair }) {
  // num: a measured-value row — numbers only; older text there (typed before 28-Nov) shows red until replaced
  // pair (21-Dec): two numbers "16.1/26.4" — the text shrinks to fit the box (8 px floor)
  const ref = useRef(null);
  const v = rtT(value);
  const bad = num && !readOnly && !!v && v !== DASH && !(pair ? RT_PAIR_OK : RT_NUM_OK).test(v);
  const half = pair && !bad && /\/$/.test(v);                    // the second value not typed yet
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !pair) return;
    let s = 12.5;
    el.style.fontSize = s + "px";
    while (s > 8 && el.scrollWidth > el.clientWidth + 1) { s -= 0.5; el.style.fontSize = s + "px"; }
  }, [value, pair]);
  return (
    <input ref={ref} className={`rt-in${left ? " rt-left" : ""}${bold ? " rt-bold" : ""}${auto ? " rt-auto" : ""}${bad ? " rt-bad" : ""}${half ? " rt-half" : ""}`} value={value || ""}
           readOnly={readOnly} placeholder={readOnly ? "" : placeholder} tabIndex={auto ? -1 : undefined}
           inputMode={num ? "decimal" : undefined}
           title={auto ? (tip || "From the breakdown slip") : bad ? (pair ? "Two values: e.g. 16.1/26.4" : "Numbers only: type the measured value")
             : half ? "Type the second value" : pair && !readOnly ? "Two values: e.g. 16.1/26.4" : undefined}
           onFocus={dash && !readOnly ? (e) => { if (e.target.value === DASH) e.target.select(); } : undefined}
           onChange={(e) => onChange && onChange(num ? (pair ? rtPairOnly(e.target.value, value) : rtNumOnly(e.target.value)) : e.target.value.toUpperCase())} />
  );
}

// 2026-12-05 (operator): Standard Data → Retro sets per parameter how its boxes are filled.
// modes[i] = { spec, b: "dash" | "okng" | "number", v: "number" | "text" | "okng" } from /api/bd-retro/one, for
// the SPEC text it was worked out for; a row whose SPEC was typed / changed here since: Auto (from the SPEC).
function rowMode(r, m) {
  const spec = rtT(r && r.spec);
  if (!spec) return null;
  if (m && m.spec === spec.toUpperCase().replace(/\s+/g, " ")) return { b: m.b, v: m.v };
  const num = retroNumSpec(spec);
  return { b: num ? "dash" : "okng", v: num ? "number" : "okng" };
}

// dashLock (25-Dec, operator: "before me dash hai ... usme only dash hi rahega", every zone but Seat Slider): while the
// sheet is filled, a "-" BEFORE row shows "-" in its three BEFORE boxes, not editable (the server keeps them "-" too).
export default function RetroSheet({ data, onChange, readOnly = true, qaSigned = false, locked = [], modes = null, dashLock = false }) {
  const d = data || {};
  const wrapRef = useRef(null);
  const [fit, setFit] = useState(1);
  // zone panels only (operator 21-Nov, utils/panelFit.js); the website keeps
  // the full-size sheet with its sideways scroll
  const panelFit = usePanelFit();
  useLayoutEffect(() => {
    const el = wrapRef.current;
    if (!el) return undefined;
    if (!panelFit) return undefined;
    const calc = () => {
      const cs = window.getComputedStyle(el);
      const w = el.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
      const f = w > 0 && w < SHEET_W ? Math.max(MIN_FIT, Math.floor((w / SHEET_W) * 1000) / 1000) : 1;
      setFit((old) => (Math.abs(old - f) < 0.002 ? old : f));
    };
    calc();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", calc);
      return () => window.removeEventListener("resize", calc);
    }
    const ro = new ResizeObserver(calc);
    ro.observe(el);
    return () => ro.disconnect();
  }, [panelFit]);
  const isAuto =(k) => !readOnly && (locked || []).includes(k);       // filled by the slip: read-only
  const ro = (k) => readOnly || (locked || []).includes(k);
  const set = (patch) => onChange && onChange({ ...d, ...patch });
  const setRow = (i, patch) => {
    const rows = (d.rows || []).map((r, j) => (j === i ? { ...r, ...patch } : r));
    set({ rows });
  };
  const setSpec = (i, v) => {
    const b = [...((((d.rows || [])[i] || {}).b) || ["", "", ""])];
    const num = retroNumSpec(v);
    if (num && b.every((x) => !rtT(x))) setRow(i, { spec: v, b: [DASH, DASH, DASH] });
    else if (!num && b.length && b.every((x) => rtT(x) === DASH)) setRow(i, { spec: v, b: ["", "", ""] });
    else setRow(i, { spec: v });
  };
  const setObs = (i, g, j, v) => {
    const r = (d.rows || [])[i] || {};
    const arr = [...(r[g] || ["", "", ""])];
    arr[j] = v;
    setRow(i, { [g]: arr });
  };
  const setSign = (key, k, v) => set({ [key]: { ...(d[key] || {}), [k]: v } });
  const ch = d.change || {};
  const mark = (key) => {
    const off = ro(`change.${key}`);
    return (
      <span className={`rt-circle${off ? "" : " rt-click"}`} title={isAuto(`change.${key}`) ? "From the breakdown slip" : undefined}
            onClick={() => !off && set({ change: { ...ch, [key]: !ch[key] } })}>{ch[key] ? "✓" : ""}</span>
    );
  };
  const rows = d.rows || [];
  const obsReady = retroObsComplete(d);
  const is2UA = RT_2UA.test(`${d.process || ""} ${d.line || ""}`);
  const signRow = (key, label) => {
    const v = d[key] || {};
    const ro = readOnly || key === "qa";
    // 25-Nov: Before / After of the result = OK / NG; End stays typed
    if (key === "result") {
      return (
        <tr>
          <td colSpan={2} className="rt-label rt-bold">{label}</td>
          <td colSpan={3}><OkNg value={v.b} ready={obsReady} editable={!readOnly} onPick={(x) => setSign(key, "b", x)} /></td>
          <td colSpan={3}><OkNg value={v.a} ready={obsReady} editable={!readOnly} onPick={(x) => setSign(key, "a", x)} /></td>
          <td colSpan={3}><In value={v.e} readOnly={ro} onChange={(x) => setSign(key, "e", x)} /></td>
          <td><In value={v.remarks} readOnly={ro} left onChange={(x) => setSign(key, "remarks", x)} /></td>
        </tr>
      );
    }
    // 25-Nov: INSPECTED BY = line leader (✍ Sign), APPROVED BY = in-charge (✓ Approve) — never typed.
    // The sheet's own format: BEFORE / AFTER / END cells; the sign goes in BEFORE and AFTER (double sign).
    if (key === "inspected" || key === "approved") {
      const hint = readOnly ? "" : key === "inspected" ? "Leader's sign (✍ Sign)" : "In-charge's sign";
      const signCell = (k) => (v.sign_id ? <SignView v={v} />
        : rtT(v[k]) ? <div className="rt-signv"><b>{nameOf(v[k])}</b></div>
        : <div className="rt-center"><span className="rt-hint">{hint}</span></div>);
      return (
        <tr className="rt-signrow">
          <td colSpan={2} className="rt-label rt-bold">{label}</td>
          <td colSpan={3}>{signCell("b")}</td>
          <td colSpan={3}>{signCell("a")}</td>
          <td colSpan={3}><In value={v.e} readOnly /></td>
          <td><In value={v.remarks} readOnly={readOnly} left onChange={(x) => setSign(key, "remarks", x)} /></td>
        </tr>
      );
    }
    if (key === "qa" && qaSigned) {
      // 2026-11-26: Quality's uploaded signature (sign_id) with name · time; older signs: the name.
      // 2026-12-14 (operator: "quality person ke sign bhi 2 honge same jaise leader and incharge ke ho rahe
      // hai before and after me"): in BEFORE and in AFTER (double sign), END empty, as INSPECTED / APPROVED
      const qCell = v.sign_id ? <SignView v={v} /> : <div className="rt-signv"><b>{nameOf(v.b)}</b></div>;
      return (
        <tr className={v.sign_id ? "rt-signrow" : undefined}>
          <td colSpan={2} className="rt-label rt-bold">{label}</td>
          <td colSpan={3} data-rt-qa="b">{qCell}</td>
          <td colSpan={3} data-rt-qa="a">{qCell}</td>
          <td colSpan={3}><In value="" readOnly /></td>
          <td><In value={v.remarks} readOnly left /></td>
        </tr>
      );
    }
    return (
      <tr>
        <td colSpan={2} className="rt-label rt-bold">{label}</td>
        <td colSpan={3}><In value={v.b} readOnly={ro} onChange={(x) => setSign(key, "b", x)} /></td>
        <td colSpan={3}><In value={v.a} readOnly={ro} onChange={(x) => setSign(key, "a", x)} /></td>
        <td colSpan={3}><In value={v.e} readOnly={ro} onChange={(x) => setSign(key, "e", x)} /></td>
        <td><In value={v.remarks} readOnly={ro} left onChange={(x) => setSign(key, "remarks", x)}
                placeholder={key === "qa" ? "Quality signs here" : ""} /></td>
      </tr>
    );
  };

  return (
    <div className="rt-wrap" ref={wrapRef}>
      <style>{RT_CSS}</style>
      <table className="rt-table" style={panelFit && fit < 1 ? { zoom: fit } : undefined}>
        <colgroup>{COLS.map((w, i) => <col key={i} style={{ width: `${w}%` }} />)}</colgroup>
        <tbody>
          <tr>
            <td colSpan={12} className="rt-title">VERIFICATION REPORT AFTER UNEXPECTED 4 M CHANGE (RETROACTIVE CHECK)</td>
          </tr>
          <tr>
            <td colSpan={2} className="rt-label">PRODUCT :-</td>
            <td colSpan={6}><In value={d.product} readOnly={ro("product")} auto={isAuto("product")} left onChange={(v) => set({ product: v })} /></td>
            <td colSpan={3}><div className="rt-flex"><span>LINE-</span>
              <In value={d.line} readOnly={ro("line")} auto={isAuto("line")} left onChange={(v) => set({ line: v })} /></div></td>
            <td><div className="rt-flex"><span>DATE :</span>
              <In value={d.date} readOnly={ro("date")} auto={isAuto("date")} left onChange={(v) => set({ date: v })} /></div></td>
          </tr>
          <tr>
            <td colSpan={2} className="rt-label">PROCESS :-</td>
            <td colSpan={9}><In value={d.process} readOnly={ro("process")} auto={isAuto("process")} left onChange={(v) => set({ process: v })} /></td>
            <td><div className="rt-flex"><span>SHIFT :</span>
              <In value={d.shift} readOnly={ro("shift")} auto={isAuto("shift")} left onChange={(v) => set({ shift: v })} /></div></td>
          </tr>
          <tr className="rt-tall">
            <td colSpan={2} className="rt-label">UNEXPECTED CHANGE (MARK) :-</td>
            <td colSpan={3} className="rt-center rt-mark">TOOL BREAKAGE / M/C B/D {mark("tool_bd")}</td>
            <td colSpan={4} className="rt-center rt-mark">POWER FAILURE/AIR PRESSURE LOW {mark("power_air")}</td>
            <td colSpan={3} className="rt-center rt-mark">OPERATOR ON UNPLANNED LEAVE {mark("op_leave")}</td>
          </tr>
          <tr>
            <td colSpan={2} className="rt-label">CHANGE POINT (DETAIL) :-</td>
            <td colSpan={10}>
              <textarea className={`rt-ta${isAuto("change_detail") ? " rt-auto" : ""}`} rows={2} value={d.change_detail || ""}
                        readOnly={ro("change_detail")} tabIndex={isAuto("change_detail") ? -1 : undefined}
                        title={isAuto("change_detail") ? "From the breakdown slip: Action taken on problem" : undefined}
                        placeholder={ro("change_detail") ? "" : "Action taken on the problem"}
                        onChange={(e) => set({ change_detail: e.target.value.toUpperCase() })} />
            </td>
          </tr>
          <tr>
            <td rowSpan={2} className="rt-center rt-bold">S.N.</td>
            <td rowSpan={2} className="rt-center rt-bold">SPEC. (PROCESS &amp;<br />PRODUCT)</td>
            <td colSpan={6} className="rt-center rt-bold">OBSERVATION (CHANGE)</td>
            <td colSpan={3} className="rt-center rt-bold">OBSERVATION<br />(CLOSING)</td>
            <td rowSpan={2} className="rt-center rt-bold">REMARKS</td>
          </tr>
          <tr>
            <td colSpan={3} className="rt-center rt-small">BEFORE UNEXPECTED CHANGE</td>
            <td colSpan={3} className="rt-center rt-small">AFTER UNEXPECTED CHANGE</td>
            <td colSpan={3} className="rt-center rt-small">END OF UNEXPECTED CHANGE</td>
          </tr>
          {rows.map((r, i) => {
            // 28-Nov: BEFORE + AFTER of a visual-check SPEC = OK / NG pick (black text); of a measured value =
            // typed (BEFORE "-" by default); END stays typed
            // 5-Dec: BEFORE "-" (then typed as AFTER / END) or OK / NG; AFTER: number / text / OK / NG; END typed
            const md = rowMode(r, modes && modes[i]);
            // BEFORE "number" (5-Dec evening): numbers only, no "-"; "-": typed like AFTER / END
            const pickOf = (g) => !!md && (g === "b" ? (md.b === "okng" || (md.b === "dash" && md.v === "okng")) : g === "a" && md.v === "okng");
            const numOf = (g) => !!md && (g === "b" ? (md.b === "number" || (md.b === "dash" && md.v === "number")) : md.v === "number");
            const pairRow = rtPairSpec(r.spec);                // 21-Dec: SLIDER FORCE = two values a/b
            const specPicks = is2UA ? rtSpecPicks(r.spec) : null;   // 21-Dec: 2UA STICKER COLOUR = the SPEC's colours
            return (
              <tr key={i} className="rt-row">
                <td className="rt-center rt-bold">{i + 1}</td>
                <td className="rt-speccell"><SpecCell value={r.spec} readOnly={ro(`rows.${i}.spec`)} auto={isAuto(`rows.${i}.spec`)}
                        tip="From Standard Data → Retro (this machine)" onChange={(v) => setSpec(i, v)} /></td>
                {["b", "a", "e"].map((g) => [0, 1, 2].map((j) => (
                  <td key={`${g}${j}`} data-rt-obs={`${i}${g}${j}`}>
                    {g === "b" && dashLock && !readOnly && md && md.b === "dash"
                      ? <In value={DASH} readOnly auto tip="Fixed: - (BEFORE)" />
                      : pickOf(g)
                      ? <OkNg value={(r[g] || [])[j]} ready editable={!readOnly} compact plain options={specPicks}
                              onPick={(v) => setObs(i, g, j, v)} />
                      : <In value={(r[g] || [])[j]} readOnly={readOnly} dash={g === "b"} num={numOf(g)} pair={pairRow && numOf(g)}
                            onChange={(v) => setObs(i, g, j, v)} />}
                  </td>
                )))}
                <td><In value={r.remarks} readOnly={readOnly} left onChange={(v) => setRow(i, { remarks: v })} /></td>
              </tr>
            );
          })}
          {signRow("result", <>RESULT CONFIRMATION<br />STATUS</>)}
          {signRow("inspected", "Inspected by :-")}
          {signRow("approved", "Approved by :-")}
          {signRow("qa", "Sign (QA) :-")}
        </tbody>
      </table>
    </div>
  );
}

const RT_CSS = `
  .rt-wrap { overflow-x:auto; padding:10px; background:#fff; }
  .rt-table { width:100%; min-width:${SHEET_W}px; border-collapse:collapse; border:2px solid #333; background:#ff9ecd;
              table-layout:fixed; font-family:Arial, Helvetica, sans-serif; }
  .rt-table td { border:1px solid #444; padding:3px 4px; font-size:12.5px; color:#111; height:30px; vertical-align:middle; }
  .rt-title { font-size:15px !important; padding:10px !important; font-weight:bold; text-align:center; }
  .rt-label { color:#222; padding-left:6px !important; }
  .rt-center { text-align:center; }
  .rt-bold { font-weight:bold; }
  .rt-small { font-size:11.5px !important; }
  .rt-mark { color:#444 !important; font-size:12px !important; }
  .rt-tall td { height:36px; }
  .rt-flex { display:flex; align-items:center; gap:4px; }
  .rt-flex span { white-space:nowrap; font-size:12.5px; }
  .rt-in { width:100%; height:100%; min-height:22px; border:none; outline:none; background:transparent; font-size:12.5px;
           font-family:inherit; color:#000; text-align:center; padding:0 2px; box-sizing:border-box; }
  .rt-in.rt-left { text-align:left; padding-left:4px; }
  .rt-in.rt-bad { color:#b91c1c; font-weight:bold; }   /* 28-Nov: text in a numbers-only box (typed earlier) */
  .rt-in.rt-half:not(:focus) { color:#b91c1c; font-weight:bold; }   /* 21-Dec: "16.1/" left without its second value */
  .rt-in, .rt-ta, .rt-up { text-transform:uppercase; }   /* 19-Nov: every entry in capitals */
  .rt-in.rt-bold { font-weight:bold; }
  .rt-in:not([readonly]):focus, .rt-ta:not([readonly]):focus { background:rgba(255,255,255,.55); }
  .rt-in:not([readonly]) { cursor:text; }
  .rt-in.rt-auto, .rt-ta.rt-auto { cursor:default; }
  .rt-ta { width:100%; border:none; outline:none; background:transparent; font-size:12.5px; font-family:inherit;
           color:#000; resize:vertical; padding:2px 4px; box-sizing:border-box; }
  .rt-circle { display:inline-flex; align-items:center; justify-content:center; width:18px; height:18px; border:1px solid #333;
               border-radius:50%; vertical-align:middle; margin-left:8px; font-weight:bold; font-size:14px; color:#000;
               user-select:none; }
  .rt-circle.rt-click { cursor:pointer; background:rgba(255,255,255,.35); }
  /* 25-Nov: SPEC on two lines, shrunk to fit */
  .rt-table tr.rt-row td { height:36px; padding:1px 3px; }
  .rt-spec { display:block; width:100%; height:32px; border:none; outline:none; background:transparent; resize:none; overflow:hidden;
             font-family:inherit; font-size:12.5px; line-height:1.15; color:#000; padding:1px 2px; box-sizing:border-box;
             text-transform:uppercase; white-space:normal; overflow-wrap:anywhere; }
  .rt-spec:not([readonly]):focus { background:rgba(255,255,255,.55); }
  .rt-spec.rt-auto { cursor:default; text-transform:none; }   /* 19-Dec: a Standard Data SPEC prints as typed (lowercase allowed) */
  .rt-okng { position:relative; min-height:22px; display:flex; align-items:center; justify-content:center; }
  .rt-okng.rt-click { cursor:pointer; background:rgba(255,255,255,.35); border-radius:4px; }
  .rt-okng .rt-ok { color:#15803d; font-size:13.5px; }
  .rt-okng .rt-ng { color:#b91c1c; font-size:13.5px; }
  .rt-okng .rt-okv { color:#000; font-size:12.5px; text-transform:uppercase; }   /* 28-Nov: a picked observation, like typed text */
  .rt-hint { color:#6b2e4d; font-size:11px; font-style:italic; opacity:.8; }
  .rt-pop { position:absolute; top:100%; left:50%; transform:translateX(-50%); z-index:30; display:flex; gap:6px; padding:6px;
            background:#fff; border:1px solid #64748b; border-radius:8px; box-shadow:0 8px 22px rgba(0,0,0,.28); }
  .rt-pop button { border:none; border-radius:6px; padding:8px 16px; font-size:14px; font-weight:800; cursor:pointer; color:#fff; }
  .rt-pop button.ok { background:#16a34a; } .rt-pop button.ng { background:#dc2626; }
  .rt-pop button.clr { background:#e2e8f0; color:#334155; font-weight:700; }
  .rt-pop button.opt { background:#e0e7ff; color:#111; border:1px solid #64748b; white-space:nowrap; padding:8px 12px; }   /* 21-Dec: SPEC picks */
  .rt-okng .rt-okv.rt-optv { font-size:10px; line-height:1.05; text-align:center; overflow-wrap:anywhere; }
  .rt-signrow td { height:52px; }
  .rt-signv { display:flex; align-items:center; justify-content:space-between; gap:6px; padding:0 3px; min-height:22px; }
  .rt-signv b { flex:0 1 auto; min-width:0; font-size:11px; letter-spacing:.01em; line-height:1.1; text-align:left;
                text-transform:uppercase; overflow-wrap:anywhere; }
  .rt-signv-img { justify-content:center; }
  .rt-signv-img img { max-width:96% !important; object-position:center !important; }
  .rt-signv img { flex:0 0 auto; height:46px; width:auto; max-width:64%; object-fit:contain; object-position:right center;
                  mix-blend-mode:multiply; }
`;

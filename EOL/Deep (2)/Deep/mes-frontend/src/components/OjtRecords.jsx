/**
 * OJT — "ON JOB TRAINING" records (2026-11-26), the second type on the Change
 * Information Note page.  Operator: the maintenance app's OJT format (Maintenance
 * Documents → OJT, TBDI / HR / F / 014) "CIN wale page ke saath add kar de, uske andar
 * do type: ek CIN ka aur dusra OJT ka" — the same form, typed by hand as there
 * ("keep it as is"), with a Form / List of saved records.  MES keeps its own records
 * (routers/ojt_records.py, /api/ojt); the maintenance app is not touched.
 * The format number comes from Standard Data → Format No. ("ojt"), else the
 * maintenance app's own TBDI / HR / F / 014, Rev 00, 20/03/2024.
 * Delete: admin / plant_head, the delete password (DeleteGuard), a backup is kept.
 * 2026-11-26 (later): an OJT MES attached to a Change Information Note (Standard Data → OJT)
 * shows its CIN number; the trainer's (line leader's) signature shows as the trainer sign;
 * OjtModal opens one record over any page (the CIN window's "🎓 OJT" button).
 * 2026-11-27 (operator): the operator signs on the screen — tapping a Signature cell
 * opens a big signing box (SignPad) and the drawn sign is saved with the record; the
 * Quality in-charge / Quality department see the OJT read-only ("quality ke liye OJT
 * ko read only rahne de"; the server refuses their saves too); the row 🗑 stays for
 * admin and production.
 * 2026-11-27 (later, operator): "CIN ke saath jo OJT attach hai usme kuchh nahi karna tha, pahle
 * jaisa kar de … standard data me jo hoga uske basis pe baki jagah reflect hoga".  The sheet is as
 * before (no editing bar); details written in Standard Data → OJT with bold / colours / pictures
 * just show that way here, and their words can still be changed in place.
 * 2026-12-05 (operator, photo of the blank form): "trainer me leader name and shift incharge section
 * incharge ka drop-down laga de taki … unke sign fetch ho jaye … current day se past date ke liye fill
 * nahi honi chahiye aur na hi future date ke liye" — Trainer is a pick from the line leaders / shift
 * in-charges / section in-charges of the login's zone (GET /api/ojt/form-info); the picked login's saved
 * signature shows as the trainer's sign.  Date of Training is fixed: today's production date (08:30 →
 * 08:30) on a new record, the record's own date on a saved one; the server refuses any other date.
 * 2026-12-05 (later, operator): "save hand type OJT in historical data okay with zone line etc filter" —
 * a hand-typed OJT gets its LINE, picked above the sheet (the paper format is unchanged; required on a
 * new record; one line → picked by itself); Historical Data → OJT lists the OJTs by zone / line / month.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import TrashIcon from "./TrashIcon";
import SignPad from "./SignPad";
import { RichEditor, RichView } from "./RichText";

const DEFAULT_FORMAT = "FORMAT NO.: TBDI / HR / F / 014, REV. NO.: 00, REV. DATE: 20/03/2024";
const row = () => ({ emp_code: "", emp_name: "", dept_area: "", signature: "" });
// 2026-11-27 — the A4 sheet shows at least 5 employee rows (operator: "by default 5 row, baki Add Row se");
// the server drops trailing blank rows, so the padding is never saved
const MIN_ROWS = 5;
const pad = (rows) => { const r = rows.slice(); while (r.length < MIN_ROWS) r.push(row()); return r; };
const blank = () => ({ id: null, training_subjects: "", duration: "", trainer: "", date_of_training: "",
                       rows: pad([]), details: "", trainer_signature: "" });
const MON = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December"];
const monthLabel = (ds) => { if (!ds) return "—"; const [y, m] = ds.split("-"); return m ? `${MON[+m]} ${y}` : ds; };
const dmy = (ds) => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ds || "")); return m ? `${m[3]}-${m[2]}-${m[1]}` : ""; };
const toForm = (r) => ({ id: r.id, training_subjects: r.training_subjects || "", duration: r.duration || "", trainer: r.trainer || "",
                         date_of_training: r.date_of_training || "", details: r.details || "",
                         trainer_signature: r.trainer_signature || "", trainer_id: r.trainer_id || null, cin_no: r.cin_no || "",
                         line_id: r.line_id || null, line_name: r.line_name || "", zone_name: r.zone_name || "",
                         rows: pad(Array.isArray(r.rows) ? r.rows.map(x => ({ ...row(), ...x })) : []) });
const bodyOf = (f) => ({ training_subjects: f.training_subjects, duration: f.duration, trainer: f.trainer, trainer_id: f.trainer_id || null,
                         line_id: f.cin_no ? null : (f.line_id || null),
                         date_of_training: f.date_of_training, rows: f.rows, details: f.details, trainer_signature: f.trainer_signature });
// 2026-12-05 — today's production date + the trainer list of the login's zone (read again for each new form)
function useFormInfo(token, on, key) {
  const [info, setInfo] = useState(null);
  useEffect(() => {
    if (!on) return undefined;
    let alive = true;
    api.get("/api/ojt/form-info", token)
      .then(r => { if (alive) setInfo({ today: (r && r.today) || "", trainers: (r && r.trainers) || [], lines: (r && r.lines) || [] }); })
      .catch(() => { if (alive) setInfo({ today: "", trainers: [], lines: [] }); });
    return () => { alive = false; };
  }, [token, on, key]);
  return info;
}
const TRAINER_GROUPS = [["leader", "Line Leaders"], ["shift_incharge", "Shift In-charges"], ["section_incharge", "Section In-charges"]];
// 2026-12-23 (operator): Training Subjects — "+ Process" picks a process of the OJT's line; the processes
// linked to it (Shift Allocation's linked groups, /api/manpower/process-links) are added with it; the box
// can still be typed by hand.  A process is written by the name in brackets: "L1_LP_01 (FLOWERING_SQUEEZING)"
// → FLOWERING_SQUEEZING; the same name twice (two PIPE_BENDING machines) is written once.
const subjOf = (n) => { const s = String(n || "").trim(); const m = /\(([^()]+)\)\s*$/.exec(s); return (m ? m[1] : s).trim(); };
const PROCS = {};                                  // line id -> [{ subj, with: [subjects added with it] }]
function useLineProcs(lineId, token, on) {
  const [, setGot] = useState(0);
  useEffect(() => {
    if (!on || !lineId || PROCS[lineId]) return undefined;
    let alive = true;
    Promise.all([api.get(`/api/manpower/processes?line_id=${lineId}`, token),
                 api.get(`/api/manpower/process-links?line_id=${lineId}`, token).catch(() => null)])
      .then(([pr, lk]) => {
        const links = (lk && lk.links) || {};
        const act = (Array.isArray(pr) ? pr : []).filter(p => p.is_active !== false && subjOf(p.process_name));
        const opts = [];
        act.forEach(p => {
          const subj = subjOf(p.process_name);
          if (opts.some(o => o.subj === subj)) return;
          const g = links[String(p.id)];
          const grp = g == null ? [subj] : [...new Set(act.filter(q => links[String(q.id)] === g).map(q => subjOf(q.process_name)))];
          opts.push({ subj, with: grp.filter(x => x !== subj), grp });
        });
        PROCS[lineId] = opts;
        if (alive) setGot(n => n + 1);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [lineId, token, on]);
  return (lineId && PROCS[lineId]) || [];
}
const addSubjects = (text, names) => {
  const have = String(text || "").split(",").map(s => s.trim()).filter(Boolean);
  const low = new Set(have.map(s => s.toUpperCase()));
  names.forEach(n => { if (!low.has(n.toUpperCase())) { have.push(n); low.add(n.toUpperCase()); } });
  return have.join(", ");
};
const SIGNS = {};                                  // login id -> signature image ("" = none)
function useSign(id, token) {
  const [, setGot] = useState(0);
  useEffect(() => {
    if (!id || SIGNS[id] !== undefined) return undefined;
    let alive = true;
    api.get(`/api/peff-approval/sign/${id}`, token)
      .then(r => { SIGNS[id] = (r && r.image) || ""; if (alive) setGot(n => n + 1); })
      .catch(() => { SIGNS[id] = ""; if (alive) setGot(n => n + 1); });
    return () => { alive = false; };
  }, [id, token]);
  return id ? SIGNS[id] || "" : "";
}
// Quality in-charge / Quality department (not admin): the OJT is view-only for them
function useQualityView() {
  const { user, isAdmin } = useAuth();
  const role = (user && user.role) || "";
  if (isAdmin || role === "admin" || role === "plant_head") return false;
  return role === "quality_incharge"
      || (role === "department" && String((user && user.departmentSlug) || "").toLowerCase() === "quality");
}
const isPic = (v) => /^data:image\//.test(String(v || ""));
function useFormatText(token) {
  const [fmt, setFmt] = useState(DEFAULT_FORMAT);
  useEffect(() => {                 // the number set in Standard Data, Format No., else the maintenance one
    let alive = true;
    api.get("/api/standard-data/format-no", token)
      .then(r => {
        const x = ((r && r.rows) || []).find(y => y.key === "ojt");
        if (alive && x && x.format_no && x.format_no.replace(/^FORMAT NO\.?\s*:-?\s*/i, "").trim()) setFmt(x.format_no);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [token]);
  return fmt;
}

// the "ON JOB TRAINING" sheet itself (the maintenance app's format)
// 2026-11-27 (operator, photo of the paper format): the sheet is an A4 PORTRAIT page like the CIN sheet —
// the logo box + company / ON JOB TRAINING header, the fields as on paper (Duration beside the date),
// S.NO / EMPLOYEE CODE NO. / EMPLOYEE NAME / DEPARTMENT / AREA / SIGNATURE, the training details, the
// trainer's signature row and the format number under the box.  Drawn at 1100 px wide (the CIN sheet's
// width) and zoomed to fit the window; the buttons sit above the page, not on it.
const PAGE_W = 1100, PAGE_H = Math.round(1100 * 297 / 210);
function useFitZoom() {
  const ref = useRef(null);
  const [z, setZ] = useState(1);
  useEffect(() => {
    const el = ref.current; if (!el) return undefined;
    const fit = () => { const w = el.clientWidth; if (w > 0) setZ(Math.min(1.2, w / PAGE_W)); };
    fit();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(fit) : null;
    if (ro) ro.observe(el); else window.addEventListener("resize", fit);
    return () => { if (ro) ro.disconnect(); else window.removeEventListener("resize", fit); };
  }, []);
  return [ref, z];
}
// details formatted in Standard Data → OJT (same test as components/RichText.jsx)
const isFormatted = (s) => /<(b|strong|i|em|u|br|div|p|span|font|img|ul|ol|li|table)\b/i.test(String(s || ""));
// the details box grows with its text (no inner scroll bar on the sheet)
function AutoText({ value, readOnly, onChange }) {
  const ref = useRef(null);
  useEffect(() => { const t = ref.current; if (t) { t.style.height = "auto"; t.style.height = t.scrollHeight + "px"; } }, [value]);
  return <textarea ref={ref} className="ojt-textarea" rows={4} value={value} readOnly={readOnly} onChange={onChange} />;
}

function OjtCard({ form, setForm, setDirty, dirty, saving, onSave, fmt, token, extra = null, readOnly: readOnlyIn = false, editOld = false,
                   onSignRow, onUnsignRow }) {
  const sign = useSign(form.trainer_id, token);
  const [padRow, setPadRow] = useState(null);     // row index being signed
  const [fitRef, zoom] = useFitZoom();
  const info = useFormInfo(token, !readOnlyIn, form.id || "new");
  // 2026-12-23 (operator: "list tab me bhi purane OJT lock kar de"): an OJT of an earlier production day
  // opens locked for every login (the server refuses the save too); the admin corrects one after ✎ Edit
  const { user: me } = useAuth();
  const isAdm = ((me && me.role) || "") === "admin";
  const [unlockId, setUnlockId] = useState(null);
  const oldDay = !!(form.id && form.date_of_training && info && info.today && form.date_of_training < info.today);
  const lockedOld = !readOnlyIn && oldDay && !(isAdm && (editOld || unlockId === form.id));
  const readOnly = readOnlyIn || lockedOld || (!readOnlyIn && !!form.id && !info);   // locked until the day is known
  const trainers = (info && info.trainers) || [];
  const manyZones = new Set(trainers.flatMap(t => t.zones || [])).size > 1;
  const inList = !!form.trainer_id && trainers.some(t => t.id === form.trainer_id);
  const trainerVal = inList ? String(form.trainer_id) : form.trainer ? "cur" : "";
  // a new record: today's production date (set by the server on Save); a saved one: its own date
  const dayShown = form.date_of_training || (!form.id && !readOnly && info ? info.today : "");
  // the line of a hand-typed OJT (above the sheet); a login with one line gets it picked
  const lines = (info && info.lines) || [];
  const lineZones = [...new Set(lines.map(l => l.zone))];
  const pickLine = (val) => {
    const l = lines.find(x => String(x.id) === val);
    setForm(f => ({ ...f, line_id: l ? l.id : null, line_name: l ? l.name : "", zone_name: l ? l.zone : "" }));
    setDirty(true);
  };
  useEffect(() => {
    if (readOnly || !info || info.lines.length !== 1) return;
    const l = info.lines[0];
    setForm(f => (f.id || f.cin_no || f.line_id ? f : { ...f, line_id: l.id, line_name: l.name, zone_name: l.zone }));
  }, [info]);   // eslint-disable-line react-hooks/exhaustive-deps
  const patch = (k, v) => { setForm(f => ({ ...f, [k]: v })); setDirty(true); };
  const procs = useLineProcs(form.line_id, token, !readOnly);
  const addProc = (subj) => {
    const o = procs.find(x => x.subj === subj); if (!o) return;
    setForm(f => ({ ...f, training_subjects: addSubjects(f.training_subjects, o.grp) }));
    setDirty(true);
  };
  const pickTrainer = (val) => {
    if (val === "cur") return;
    const t = trainers.find(x => String(x.id) === val);
    setForm(f => {
      const sameSign = !f.trainer_signature || f.trainer_signature === f.trainer;
      return { ...f, trainer: t ? t.name : "", trainer_id: t ? t.id : null,
               trainer_signature: sameSign ? (t ? t.name : "") : f.trainer_signature };
    });
    setDirty(true);
  };
  const patchRow = (i, k, v) => { setForm(f => ({ ...f, rows: f.rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)) })); setDirty(true); };
  const addRow = () => { setForm(f => ({ ...f, rows: [...f.rows, row()] })); setDirty(true); };
  const delRow = (i) => {
    setForm(f => ({ ...f, rows: pad(f.rows.filter((_, j) => j !== i)) }));
    setDirty(true);
  };
  const filled = (r) => !!(r.emp_code || r.emp_name || r.dept_area || r.signature);
  return (
    <div className="ojt-card">
      <div className="ojt-toolbar">
        {form.cin_no ? <span className="ojt-cin">Attached to {form.cin_no}{form.line_name ? ` · ${form.line_name}` : ""}</span>
          : readOnly ? (form.line_name ? <span className="ojt-line">{form.zone_name ? `${form.zone_name} · ` : ""}{form.line_name}</span> : <span />)
          : <label className={`ojt-linepick${form.line_id ? "" : " need"}`}>Line
              <select data-ojt-line="" value={form.line_id ? String(form.line_id) : ""} onChange={e => pickLine(e.target.value)}
                      title="The line of this OJT: Historical Data → OJT lists it under this zone / line">
                <option value="">{info ? "— Select line —" : "Loading…"}</option>
                {form.line_id && !lines.some(l => l.id === form.line_id) && <option value={String(form.line_id)}>{form.line_name || `Line ${form.line_id}`}</option>}
                {lineZones.map(z => (
                  <optgroup key={z || "-"} label={z || "No zone"}>
                    {lines.filter(l => l.zone === z).map(l => <option key={l.id} value={String(l.id)}>{l.name}</option>)}
                  </optgroup>))}
              </select></label>}
        <div className="ojt-actions">
          {lockedOld ? <>
            <span className="ojt-lock" data-ojt-locked="">🔒 OJT of {dmy(form.date_of_training)}: locked{isAdm ? "" : " (only the admin can correct it)"}</span>
            {isAdm && <button type="button" className="ojt-editbtn" data-ojt-edit="" onClick={() => setUnlockId(form.id)}
                              title="Admin: open this OJT of an earlier day for correction">✎ Edit</button>}</>
          : readOnly ? <span className="ojt-ro" title="View only">👁 View only</span> : <>
          {dirty && <span className="ojt-dirty">Unsaved</span>}
          <button type="button" className="ojt-save" onClick={onSave} disabled={saving || !dirty}>
            {saving ? "Saving…" : form.id ? "💾 Update" : "💾 Save"}</button></>}
          {extra}
        </div>
      </div>
      <div className="ojt-fit" ref={fitRef}>
        <div className="ojt-page" style={{ zoom, width: PAGE_W, minHeight: PAGE_H }}>
          <div className="ojt-sheet">
            <div className="ojt-head">
              <div className="ojt-logo"><img src="/logo.jpg" alt="Toyota Boshoku" /><div>TOYOTA BOSHOKU</div></div>
              <div className="ojt-titles">
                <div className="ojt-company">TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</div>
                <div className="ojt-doc">ON JOB TRAINING</div>
              </div>
            </div>
            <div className="ojt-fields">
              <label className="ojt-field ojt-wide"><span className="ojt-flabel">Training Subjects</span>
                <input className="ojt-finput" data-ojt-subj="" value={form.training_subjects} readOnly={readOnly} onChange={e => patch("training_subjects", e.target.value)} />
                {!readOnly && procs.length > 0 && (
                  <select className="ojt-psel" data-ojt-proc="" value="" onChange={e => addProc(e.target.value)}
                          title="Add a process of the line: its linked processes come with it. You can also type in the box.">
                    <option value="">＋ Process</option>
                    {procs.map(o => <option key={o.subj} value={o.subj}>{o.subj}{o.with.length ? `  (+ ${o.with.join(", ")})` : ""}</option>)}
                  </select>)}</label>
              <label className="ojt-field ojt-wide"><span className="ojt-flabel">Trainer</span>
                {readOnly ? <input className="ojt-finput" value={form.trainer} readOnly />
                  : <select className="ojt-finput ojt-fsel" data-ojt-trainer="" value={trainerVal} onChange={e => pickTrainer(e.target.value)}
                            title="Line leader / shift in-charge / section in-charge: the picked person's signature shows as the trainer's">
                      <option value="">{info ? "— Select trainer —" : "Loading…"}</option>
                      {trainerVal === "cur" && <option value="cur">{form.trainer}</option>}
                      {TRAINER_GROUPS.map(([role, label]) => {
                        const list = trainers.filter(t => t.role === role);
                        return list.length ? (
                          <optgroup key={role} label={label}>
                            {list.map(t => <option key={t.id} value={String(t.id)}>
                              {t.name}{manyZones && t.zones && t.zones.length ? ` · ${t.zones.join(", ")}` : ""}{t.signed ? "" : " (no sign saved)"}</option>)}
                          </optgroup>) : null;
                      })}
                    </select>}</label>
              <div className="ojt-frow">
                <label className="ojt-field"><span className="ojt-flabel">Date of Training</span>
                  <input className="ojt-finput ojt-fdate" data-ojt-date="" style={{ maxWidth: 260 }} value={dmy(dayShown)} readOnly tabIndex={-1}
                         placeholder="dd-mm-yyyy" title={readOnly ? undefined : "Fixed: an OJT is filled for today only (no past or future date)"} /></label>
                <label className="ojt-field"><span className="ojt-flabel">Duration</span>
                  <input className="ojt-finput" value={form.duration} readOnly={readOnly} onChange={e => patch("duration", e.target.value)} /></label>
              </div>
            </div>
            <table className="ojt-tbl">
              <colgroup><col style={{ width: "10%" }} /><col style={{ width: "21%" }} /><col style={{ width: "26%" }} />
                <col style={{ width: "24%" }} /><col style={{ width: "19%" }} /></colgroup>
              <thead>
                <tr><th>S.No.</th><th>Employee Code No.</th><th>Employee Name</th><th>Department / Area</th><th>Signature</th></tr>
              </thead>
              <tbody>
                {form.rows.map((r, i) => (
                  <tr key={i}>
                    <td className="sno">
                      {i + 1}
                      {!readOnly && filled(r) && (
                        <button type="button" className="ojt-rowdel" data-delete="icon" title="Remove row" aria-label={`Remove row ${i + 1}`}
                                onClick={() => delRow(i)}><TrashIcon size={14} /></button>)}
                    </td>
                    {["emp_code", "emp_name", "dept_area"].map(k => (
                      <td key={k}><input className="ojt-cell" value={r[k]} readOnly={readOnly} onChange={e => patchRow(i, k, e.target.value)} /></td>
                    ))}
                    <td className="ojt-signtd">
                      {readOnly
                        ? (isPic(r.signature) ? <img className="ojt-rsign" src={r.signature} alt="signature" /> : <span className="ojt-signtxt">{r.signature}</span>)
                        : <button type="button" className="ojt-signbtn" data-ojt-sign={i} onClick={() => setPadRow(i)}
                                  title={r.signature ? "Tap to sign again" : "Tap to sign"}>
                            {isPic(r.signature) ? <img className="ojt-rsign" src={r.signature} alt="signature" />
                              : r.signature ? <span className="ojt-signtxt">{r.signature}</span>
                              : (filled(r) ? <span className="ojt-signhint">✍ Tap to sign</span> : null)}
                          </button>}
                      {/* 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the admin deletes a row's signature */}
                      {onUnsignRow && !readOnly && form.id && r.signature && (
                        <button type="button" className="ojt-signdel" data-delete="icon" title="Delete this signature (admin)"
                                aria-label={`Delete the signature of row ${i + 1}`} onClick={() => onUnsignRow(i)}><TrashIcon size={14} /></button>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!readOnly && <div className="ojt-addwrap"><button type="button" className="ojt-addrow" onClick={addRow}>+ Add Row</button></div>}
            <div className="ojt-details">
              <div className="ojt-flabel">Details of Given Training :-</div>
              {isFormatted(form.details)
                ? (readOnly ? <RichView value={form.details} className="ojt-textarea" />
                    : <RichEditor value={form.details} onChange={v => patch("details", v)} className="ojt-textarea" bar="none" />)
                : <AutoText value={form.details} readOnly={readOnly} onChange={e => patch("details", e.target.value)} />}
            </div>
            <div className="ojt-signrow">
              <span className="ojt-flabel">Signature of Trainer</span>
              {/* 2026-12-06 — the trainer's saved sign only, never the name (operator) */}
              <span className="ojt-signbox" data-ojt-tsign="">
                {sign ? <img className="ojt-sign" src={sign} alt="Signature of trainer" />
                  : (!readOnly && form.trainer_id && SIGNS[form.trainer_id] === "" ? <span className="ojt-signnone">No saved signature</span> : null)}
              </span>
            </div>
          </div>
          <div className="ojt-format">{fmt.replace(/:\s*/g, ":- ").replace(/:-\s*-\s*/g, ":- ")}</div>
        </div>
      </div>
      {padRow != null && !readOnly && (
        <SignPad title="Operator signature"
                 who={[form.rows[padRow] && form.rows[padRow].emp_name, form.rows[padRow] && form.rows[padRow].emp_code].filter(Boolean).join(" · ")}
                 onClose={() => setPadRow(null)}
                 onSave={(url) => { const i = padRow; setPadRow(null);
                                    if (onSignRow) onSignRow(i, url); else patchRow(i, "signature", url); }} />
      )}
    </div>
  );
}

// 2026-12-18: the admin deletes row i's signature (DELETE /api/ojt/{id}/sign, with the delete password); the name stays
async function ojtUnsign(form, i, dirty, token, done, say) {
  const r = form && form.rows && form.rows[i];
  if (!form || !form.id || !r || !r.signature) return;
  if (dirty) { say("Save the changes first, then delete the signature"); return; }
  const who = [r.emp_name, r.emp_code].filter(Boolean).join(" · ") || `row ${i + 1}`;
  if (!window.confirm(`Delete the signature of ${who}?\n\nThe name stays; the row can be signed again.`)) return;
  try {
    const out = await api.delete(`/api/ojt/${form.id}/sign?row=${i}`, token);
    done(toForm(out));
    say("Signature deleted");
  } catch (e) {
    const m = String((e && e.message) || e);
    if (!/Delete cancelled/i.test(m)) say("Not deleted: " + m);
  }
}
// the form with row i signed (the drawn PNG)
const withSign = (f, i, url) => ({ ...f, rows: f.rows.map((r, j) => (j === i ? { ...r, signature: url } : r)) });

// 2026-11-26: one OJT record over any page (the CIN window's "🎓 OJT")
export function OjtModal({ id, token, onClose, readOnly = false, editOld = false }) {
  const [form, setForm] = useState(null);
  const [err, setErr] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState("");
  const fmt = useFormatText(token);
  const qView = useQualityView();
  useEffect(() => {
    let alive = true;
    api.get(`/api/ojt/${id}`, token)
      .then(r => { if (alive) setForm(toForm(r)); })
      .catch(e => { if (alive) setErr((e && e.message) || "Could not load the OJT"); });
    return () => { alive = false; };
  }, [id, token]);
  const close = () => { if (dirty && !window.confirm("The OJT has unsaved entries. Close anyway?")) return; onClose(); };
  const save = async (f0) => {
    const f = f0 && f0.rows ? f0 : form;
    setSaving(true);
    try { const r = await api.put(`/api/ojt/${f.id}`, bodyOf(f), token); setForm(toForm(r)); setDirty(false); setNote(f0 && f0.rows ? "Sign saved ✓" : "Saved ✓"); }
    catch (e) { setDirty(true); setNote("Not saved: " + ((e && e.message) || "error")); }
    finally { setSaving(false); setTimeout(() => setNote(""), 2800); }
  };
  const signRow = (i, url) => { const nf = withSign(form, i, url); setForm(nf); save(nf); };
  const { user } = useAuth();
  const unsignRow = (i) => ojtUnsign(form, i, dirty, token, setForm, (m) => { setNote(m); setTimeout(() => setNote(""), 2800); });
  return (
    <div role="dialog" aria-label="On Job Training" style={{ position: "fixed", inset: 0, zIndex: 10600, background: "rgba(15,23,42,.55)",
         overflowY: "auto", padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 16px) 12px 16px" }}>
      <style>{OJT_CSS}</style>
      <div style={{ maxWidth: 1180, margin: "0 auto", background: "#fff", borderRadius: 12, padding: 14 }}>
        {err ? <div style={{ padding: 20, color: "#b91c1c", fontWeight: 700 }}>{err}
                 <button type="button" className="ojt-close" onClick={onClose} style={{ marginLeft: 12 }}>✕</button></div>
          : !form ? <div style={{ padding: 20, color: "#64748b" }}>Loading…</div>
          : <OjtCard form={form} setForm={setForm} setDirty={setDirty} dirty={dirty} saving={saving} onSave={() => save()} fmt={fmt} token={token}
                     readOnly={readOnly || qView} editOld={editOld} onSignRow={signRow}
                     onUnsignRow={(user && user.role) === "admin" && !readOnly && !qView ? unsignRow : undefined}
                     extra={<button type="button" className="ojt-close" title="Close" aria-label="Close" onClick={close}>✕</button>} />}
        {note && <div style={{ marginTop: 8, fontSize: 13, fontWeight: 700, color: /^Not/.test(note) ? "#b91c1c" : "#15803d" }}>{note}</div>}
      </div>
    </div>
  );
}

// 2026-12-05 (operator): Standard Data → Format No. — a tap on "On Job Training (OJT)" shows its
// blank format (view only: nothing typed, nothing saved).
export function OjtFormat({ token }) {
  const fmt = useFormatText(token);
  const [form] = useState(blank);
  const noop = () => {};
  return (
    <>
      <style>{OJT_CSS}</style>
      <OjtCard form={form} setForm={noop} setDirty={noop} dirty={false} saving={false} onSave={noop}
               fmt={fmt} token={token} readOnly />
    </>
  );
}

export default function OjtRecords({ token, canDel }) {
  const [tab, setTab] = useState("form");
  const [form, setForm] = useState(blank());
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [records, setRecords] = useState(null);
  const [q, setQ] = useState("");
  const [toast, setToast] = useState("");
  const [delBusy, setDelBusy] = useState(0);
  const fmt = useFormatText(token);
  const qView = useQualityView();
  const flash = (m) => { setToast(m); setTimeout(() => setToast(""), 2800); };

  const load = useCallback(() => {
    api.get("/api/ojt", token)
      .then(r => setRecords((r && r.items) || []))
      .catch(e => { setRecords([]); flash(/404/.test(String(e && e.message)) ? "OJT starts after the next MES-API restart" : "Could not load the records"); });
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const newForm = () => {
    if (dirty && !window.confirm("The form has unsaved entries. Start a new record anyway?")) return;
    setForm(blank()); setDirty(false); setTab("form");
  };
  // 2026-11-27 — the list carries no signature pictures: open = the full record
  const openRecord = (r) => {
    if (dirty && !window.confirm("The form has unsaved entries. Open this record anyway?")) return;
    api.get(`/api/ojt/${r.id}`, token)
      .then(full => { setForm(toForm(full)); setDirty(false); setTab("form"); })
      .catch(e => flash("Could not open: " + ((e && e.message) || "error")));
  };
  const save = async (f0) => {
    const f = f0 && f0.rows ? f0 : form;
    if (!f.id && !f.line_id) { flash("Pick the line first (above the sheet)"); return; }
    setSaving(true);
    const body = bodyOf(f);
    try {
      const r = f.id ? await api.put(`/api/ojt/${f.id}`, body, token) : await api.post("/api/ojt", body, token);
      if (r && r.id) setForm(toForm(r));
      setDirty(false); flash(f0 && f0.rows ? "Sign saved ✓" : f.id ? "Updated ✓" : "Saved ✓"); load();
    } catch (e) { setDirty(true); flash("Not saved: " + ((e && e.message) || "error")); }
    finally { setSaving(false); }
  };
  // a drawn sign: saved at once on a saved record; on a new one with the next Save
  const signRow = (i, url) => {
    const nf = withSign(form, i, url); setForm(nf);
    if (nf.id) save(nf); else { setDirty(true); flash("Signed — press Save to keep the record"); }
  };
  const { user } = useAuth();
  const unsignRow = (i) => ojtUnsign(form, i, dirty, token, (f) => { setForm(f); load(); }, flash);
  const remove = (r, e) => {
    if (e) e.stopPropagation();
    if (!window.confirm(`Delete the OJT record "${r.training_subjects || "(no subject)"}"${r.date_of_training ? ` of ${dmy(r.date_of_training)}` : ""}?\n\n`
      + "A copy is kept in a backup and can be restored on request.")) return;
    setDelBusy(r.id);
    api.delete(`/api/ojt/${r.id}`, token)
      .then(() => { if (form.id === r.id) { setForm(blank()); setDirty(false); } flash("Deleted"); load(); })
      .catch(er => { const m = String((er && er.message) || er); if (!/Delete cancelled/.test(m)) flash("Delete failed: " + m); })
      .finally(() => setDelBusy(0));
  };

  const listRows = useMemo(() => {
    const arr = (records || []).map(r => ({ ...r, subject: r.training_subjects || "(no subject)", month: monthLabel(r.date_of_training) }));
    if (!q.trim()) return arr;
    const s = q.trim().toLowerCase();
    return arr.filter(r => r.subject.toLowerCase().includes(s) || r.month.toLowerCase().includes(s)
                           || String(r.trainer || "").toLowerCase().includes(s));
  }, [records, q]);

  return (
    <div style={{ marginTop: 16 }}>
      <style>{OJT_CSS}</style>
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <button type="button" className={`ojt-tab${tab === "form" ? " on" : ""}`} onClick={() => setTab("form")}>📝 Form</button>
        <button type="button" className={`ojt-tab${tab === "list" ? " on" : ""}`} onClick={() => { setTab("list"); load(); }}>
          📋 List ({records ? records.length : "…"})</button>
        {tab === "form" && !qView && <button type="button" className="ojt-new" onClick={newForm}>+ New OJT Record</button>}
      </div>
      {tab === "form" ? (
        <div className="ojt-panel">
          <OjtCard form={form} setForm={setForm} setDirty={setDirty} dirty={dirty} saving={saving} onSave={() => save()} fmt={fmt} token={token}
                   readOnly={qView} onSignRow={signRow}
                   onUnsignRow={(user && user.role) === "admin" && !qView ? unsignRow : undefined} />
        </div>
      ) : (
        <div className="ojt-panel" style={{ padding: "16px 18px" }}>
          <input className="ojt-search" placeholder="🔍 Search by month / subject / trainer…" value={q} onChange={e => setQ(e.target.value)} />
          {records === null && <div className="ojt-empty">Loading…</div>}
          {records && listRows.length === 0 && (
            <div className="ojt-empty">{records.length ? "No record matches the search." : "No OJT records yet. Go to Form → fill → Save."}</div>
          )}
          <div className="ojt-list">
            {listRows.map(r => (
              <div key={r.id} className="ojt-item" role="button" tabIndex={0} onClick={() => openRecord(r)}
                   onKeyDown={e => { if (e.key === "Enter") openRecord(r); }}>
                {canDel && (
                  <button type="button" data-delete="icon" className="ojt-item-del" title="Delete this record"
                          aria-label={`Delete ${r.subject}`} disabled={delBusy === r.id} onClick={e => remove(r, e)}>
                    <TrashIcon size={15} /></button>
                )}
                <span className="ojt-item-month">{r.month}</span>
                {r.cin_no && <span className="ojt-item-cin" title="Attached to this Change Information Note">{r.cin_no}</span>}
                <div className="ojt-item-subj">{r.subject}</div>
                <div className="ojt-item-meta">Trainer: <b>{r.trainer || "—"}</b> · {r.count} employee{r.count === 1 ? "" : "s"}
                  {r.date_of_training ? ` · ${dmy(r.date_of_training)}` : ""}{r.line_name ? ` · ${r.line_name}` : ""}</div>
              </div>
            ))}
          </div>
        </div>
      )}
      {toast && <div className="ojt-toast">{toast}</div>}
    </div>
  );
}

const OJT_CSS = `
  .ojt-tab { border:1px solid #cbd5e1; background:#fff; color:#475569; font-weight:800; font-size:14px; padding:9px 22px;
             border-radius:10px 10px 0 0; cursor:pointer; font-family:inherit; }
  .ojt-tab.on { background:#1e40af; color:#fff; border-color:#1e40af; }
  .ojt-new { margin-left:auto; border:1px solid #1e40af; background:#1e40af; color:#fff; border-radius:8px; padding:8px 16px;
             font-size:13px; font-weight:700; cursor:pointer; font-family:inherit; }
  .ojt-panel { background:#fff; border:1px solid #e2e8f0; border-radius:0 12px 12px 12px; padding:16px; box-shadow:0 1px 3px rgba(0,0,0,.05); }
  .ojt-save { border:1.5px solid #1e40af; background:#1e40af; color:#fff; border-radius:8px; padding:8px 14px; font-size:12.5px;
              font-weight:700; cursor:pointer; font-family:inherit; }
  .ojt-save:disabled { opacity:.5; cursor:default; }
  .ojt-dirty { font-size:11px; font-weight:700; color:#b45309; }
  .ojt-ro { font-size:12px; font-weight:800; color:#475569; background:#f1f5f9; border:1px solid #e2e8f0;
            border-radius:99px; padding:5px 12px; white-space:nowrap; }
  .ojt-close { border:1px solid #fca5a5; background:#fee2e2; color:#b91c1c; border-radius:8px; padding:7px 11px; font-weight:800;
               cursor:pointer; font-family:inherit; }
  .ojt-item-cin { margin-left:6px; font-size:11px; font-weight:800; color:#a21caf; background:#fdf4ff; border:1px solid #f0abfc;
                  display:inline-block; padding:1px 8px; border-radius:99px; }
  .ojt-search { width:100%; max-width:360px; box-sizing:border-box; border:1.5px solid #cbd5e1; border-radius:9px; padding:9px 12px;
                font-size:13.5px; font-family:inherit; outline:none; margin-bottom:14px; }
  .ojt-list { display:grid; gap:12px; grid-template-columns:repeat(auto-fill, minmax(280px, 1fr)); }
  .ojt-item { border:1px solid #e2e8f0; border-left:4px solid #1e40af; border-radius:12px; padding:14px 16px; cursor:pointer;
              background:#fff; position:relative; }
  .ojt-item:hover { box-shadow:0 8px 22px rgba(15,23,42,.10); }
  .ojt-item-month { font-size:11px; font-weight:800; text-transform:uppercase; letter-spacing:.05em; color:#1e3a8a;
                    background:#eff6ff; display:inline-block; padding:2px 10px; border-radius:99px; }
  .ojt-item-subj { font-size:15px; font-weight:800; color:#0f172a; margin-top:8px; line-height:1.25; padding-right:30px; }
  .ojt-item-meta { font-size:12px; color:#64748b; margin-top:6px; }
  .ojt-item-del { position:absolute; top:10px; right:10px; display:inline-flex; align-items:center; justify-content:center;
                  width:28px; height:28px; padding:0; border-radius:6px; cursor:pointer; }
  .ojt-empty { text-align:center; color:#94a3b8; padding:40px; font-size:14px; }
  .ojt-toast { position:fixed; bottom:26px; left:50%; transform:translateX(-50%); background:#0f172a; color:#fff; padding:12px 22px;
               border-radius:10px; font-size:13px; font-weight:600; z-index:300; box-shadow:0 8px 24px rgba(0,0,0,.25); }

  /* 2026-11-27 — the A4 portrait sheet (paper format TBDI / HR / F / 014) */
  .ojt-card { background:transparent; }
  .ojt-toolbar { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; margin:0 0 10px; }
  .ojt-actions { display:flex; gap:8px; align-items:center; margin-left:auto; }
  .ojt-line { font-size:13px; font-weight:800; color:#1e3a8a; background:#eff6ff; border:1px solid #bfdbfe; border-radius:99px; padding:4px 12px; }
  .ojt-linepick { display:inline-flex; align-items:center; gap:8px; font-size:13px; font-weight:800; color:#334155; }
  .ojt-linepick select { border:1.5px solid #cbd5e1; border-radius:8px; padding:7px 10px; font-size:14px; font-weight:700; color:#0f172a;
                         background:#fff; font-family:inherit; min-width:190px; cursor:pointer; }
  .ojt-linepick.need select { border-color:#f59e0b; background:#fffbeb; }
  .ojt-cin { font-size:13px; font-weight:800; color:#a21caf; background:#fdf4ff; border:1px solid #f0abfc; border-radius:99px; padding:4px 12px; }
  .ojt-fit { width:100%; overflow:hidden; }
  .ojt-page { box-sizing:border-box; background:#fff; margin:0 auto; padding:34px 30px 22px; display:flex; flex-direction:column;
              font-family:Arial, Helvetica, sans-serif; color:#000; box-shadow:0 1px 6px rgba(15,23,42,.16); }
  .ojt-sheet { flex:1; display:flex; flex-direction:column; border:2.5px solid #000; }
  .ojt-head { display:flex; border-bottom:2.5px solid #000; }
  .ojt-logo { width:230px; flex:none; border-right:2.5px solid #000; display:flex; flex-direction:column; align-items:center;
              justify-content:center; padding:8px 6px; }
  .ojt-logo img { height:64px; object-fit:contain; }
  .ojt-logo div { font-size:13px; font-weight:700; letter-spacing:.02em; margin-top:2px; }
  .ojt-titles { flex:1; display:flex; flex-direction:column; }
  .ojt-company { flex:1.3; display:flex; align-items:center; justify-content:center; font-size:33px; font-weight:800; white-space:nowrap;
                 border-bottom:2.5px solid #000; letter-spacing:.01em; text-align:center; }
  .ojt-doc { flex:1; display:flex; align-items:center; justify-content:center; font-size:26px; letter-spacing:.03em; padding:4px 0; }
  .ojt-fields { padding:18px 12px 14px; border-bottom:2.5px solid #000; }
  .ojt-field { display:flex; align-items:flex-end; gap:0; padding:9px 0; }
  .ojt-wide .ojt-finput { max-width:640px; }
  .ojt-frow { display:grid; grid-template-columns:1fr 1fr; gap:0 60px; }
  .ojt-flabel { font-size:18px; font-weight:700; text-transform:uppercase; white-space:nowrap; padding-bottom:3px; }
  .ojt-finput { flex:1; min-width:0; border:none; border-bottom:1.6px solid #000; background:transparent; font-size:19px; color:#0f172a;
                padding:3px 6px; font-family:inherit; outline:none; margin-left:4px; }
  .ojt-finput:focus { border-bottom-color:#1e40af; background:#f8fbff; }
  .ojt-finput[type=date] { max-width:260px; }
  .ojt-fsel { cursor:pointer; max-width:640px; padding:3px 2px; }
  .ojt-lock { font-size:13px; font-weight:800; color:#92400e; background:#fffbeb; border:1px solid #fde68a; border-radius:99px; padding:5px 12px; }
  .ojt-editbtn { background:#6d28d9; color:#fff; border:none; border-radius:8px; padding:7px 14px; font-size:14px; font-weight:700;
                 cursor:pointer; font-family:inherit; }
  .ojt-psel { flex:none; align-self:center; margin-left:10px; max-width:190px; border:1.5px solid #93c5fd; border-radius:8px; background:#eff6ff;
              color:#1e3a8a; font-size:15px; font-weight:700; padding:5px 8px; cursor:pointer; font-family:inherit; }
  @media print { .ojt-psel { display:none !important; } }
  .ojt-fdate { cursor:default; }
  .ojt-fdate:focus { border-bottom-color:#000; background:transparent; }
  .ojt-tbl { width:100%; border-collapse:collapse; table-layout:fixed; }
  .ojt-tbl th { border-bottom:2px solid #000; border-right:1.6px solid #000; font-size:17px; font-weight:700; padding:14px 6px; white-space:nowrap;
                text-transform:uppercase; background:#fff; }
  .ojt-tbl th:last-child, .ojt-tbl td:last-child { border-right:none; }
  .ojt-tbl td { border-bottom:1.6px solid #000; border-right:1.6px solid #000; padding:0; height:58px; }
  .ojt-tbl td.sno { text-align:center; font-size:18px; font-weight:700; position:relative; }
  .ojt-cell { width:100%; height:100%; box-sizing:border-box; border:none; background:transparent; padding:6px 10px; font-size:18px;
              color:#0f172a; font-family:inherit; outline:none; }
  .ojt-cell:focus { background:#eff6ff; }
  .ojt-rowdel { position:absolute; left:4px; top:50%; transform:translateY(-50%); display:inline-flex; align-items:center;
                justify-content:center; width:26px; height:26px; padding:0; border-radius:6px; cursor:pointer; }
  .ojt-signtd { padding:0 !important; position:relative; }
  .ojt-signdel { position:absolute; right:3px; top:3px; display:inline-flex; align-items:center; justify-content:center; width:26px;
                 height:26px; padding:0; border:none; border-radius:6px; background:rgba(255,255,255,.85); cursor:pointer; }
  @media print { .ojt-signdel { display:none !important; } }
  .ojt-signbtn { display:flex; align-items:center; justify-content:center; width:100%; height:100%; min-height:56px; padding:3px 6px;
                 border:none; background:transparent; cursor:pointer; font-family:inherit; }
  .ojt-signbtn:hover, .ojt-signbtn:focus-visible { background:#eff6ff; outline:none; }
  .ojt-signhint { font-size:15px; font-weight:700; color:#2563eb; }
  .ojt-signtxt { font-size:17px; color:#0f172a; padding:6px 10px; display:inline-block; }
  .ojt-rsign { max-height:50px; max-width:100%; object-fit:contain; display:block; }
  .ojt-addwrap { padding:10px 12px 0; }
  .ojt-addrow { display:inline-flex; align-items:center; gap:7px; border:1px solid #cbd5e1; background:#f8fafc; border-radius:8px;
                cursor:pointer; font-size:15px; font-weight:700; color:#334155; padding:8px 16px; font-family:inherit; }
  .ojt-details { flex:1; padding:16px 12px 10px; display:flex; flex-direction:column; gap:8px; }
  .ojt-textarea { width:100%; box-sizing:border-box; min-height:150px; border:none; background:transparent; padding:2px 4px;
                  font-size:18px; line-height:1.55; color:#0f172a; resize:none; overflow:hidden; font-family:inherit; outline:none; }
  .ojt-textarea:focus { background:#f8fbff; }
  .ojt-signrow { display:flex; align-items:center; gap:18px; border-top:2.5px solid #000; padding:16px 12px 16px 120px; min-height:84px; }
  .ojt-signbox { display:inline-flex; align-items:flex-end; justify-content:center; flex:0 1 300px; min-width:0; min-height:60px;
                 border-bottom:1.6px solid #000; padding:0 6px 2px; margin-left:4px; }
  .ojt-signnone { font-size:14px; color:#64748b; padding-bottom:4px; }
  .ojt-sign { max-height:56px; max-width:190px; object-fit:contain; mix-blend-mode:multiply; }
  .ojt-format { text-align:center; font-size:17px; padding:18px 0 4px; }
`;

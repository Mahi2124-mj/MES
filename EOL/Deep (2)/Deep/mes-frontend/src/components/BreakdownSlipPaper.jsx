/**
 * Read-only BREAK DOWN SLIP (TBDI / MAINT. / F / 001) — the same paper format
 * and logo as the Maintenance_DX (9965) slip: letterhead, header grid,
 * category ticks, time grid, production problem, the maintenance / tool-room
 * half, spares and the four names.  Used by Historical → Breakdown History.
 *
 * Maintenance_DX slips are loaded in full from /api/breakdown-history/slip;
 * MES entries show the fields they carry.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { MAINT_SRC, downloadSlipPdf } from "./breakdownSlipPdf";
import SlipVideo from "./SlipVideo";
import RetroSheet from "./RetroSheet";
import RejectDialog from "./RejectDialog";
import TrashIcon from "./TrashIcon";
import { sheetName } from "../utils/sheetName";

// 2026-11-19 — the back side: the RETROACTIVE CHECK (/api/bd-retro).  Opt-in
// (`showRetro`), so the MANAGEMENT dashboard's slip view stays as it was.
export const RT_LABEL = {
  pending: "To fill", draft: "Draft", returned: "Rejected", incharge: "With In-charge", approved: "Approved",
  submitted: "With Quality", signed: "Signed",
};
// 25-Nov flow (same rules as the API): fill → OK / NG → ✍ Sign (line leader) → Send to In-charge
// → ✓ Approve (in-charge) → Send to Quality (in-charge) → Quality signs
const rtTxt = (v) => String(v ?? "").trim();
export function retroMissing(d, forSign = false) {
  if (!d) return [];
  const miss = [];
  if (!rtTxt(d.change_detail)) miss.push("CHANGE POINT (DETAIL)");
  const rows = d.rows || [];
  if (!rows.some((r) => rtTxt(r.spec))) miss.push("at least one SPEC. row");
  const bad = rows.map((r, i) => (rtTxt(r.spec) && !["b", "a"].every((g) => [0, 1, 2].every((j) => rtTxt((r[g] || [])[j])))) ? i + 1 : 0)
                  .filter(Boolean);
  if (bad.length) miss.push(`OBSERVATION (CHANGE) of S.N. ${bad.join(", ")}`);
  const res = d.result || {};
  if (!["OK", "NG"].includes(res.b) || !["OK", "NG"].includes(res.a)) miss.push("RESULT CONFIRMATION STATUS (OK / NG, Before and After)");
  if (!forSign && !(d.inspected || {}).sign_id) miss.push("✍ Sign (line leader)");
  return miss;
}

// auto slips have a camera clip (breakdown clipper) — ▶ Video, as on the 9965 slip
const AUTO_SRC = { "AUTO-MAINT": "maintenance", "AUTO-TOOLROOM": "toolroom" };

const SRC_LABEL = {
  "AUTO-MAINT": "Auto slip · Maintenance", "AUTO-TOOLROOM": "Auto slip · Tool Room",
  "MANUAL": "Manual slip", "MES-LOG": "MES entry", "MES-SLIP": "MES slip",
};
const STAGE_CLR = {
  PENDING_PRODUCTION: ["#fef3c7", "#b45309"], PENDING_MAINTENANCE: ["#fee2e2", "#b91c1c"],
  COMPLETED: ["#dcfce7", "#15803d"], CLOSED: ["#dcfce7", "#15803d"], RESOLVED: ["#dcfce7", "#15803d"],
};
const FOOTER = { format_no: "TBDI / MAINT. / F / 001", rev_no: "00", rev_date: "20/03/2024" };

const txt = (v) => (v === null || v === undefined || String(v).trim() === "" ? "" : String(v));
const parseSpares = (v) => {
  if (!v) return [];
  if (Array.isArray(v)) return v;
  try { const j = JSON.parse(v); return Array.isArray(j) ? j : []; } catch { return []; }
};

function Cell({ label, value, wrap, k }) {
  return (
    <div className="bds-cell" data-k={k}>
      <div className="bds-cell-label">{label} :-</div>
      <div className="bds-cell-input">
        <div className={wrap ? "bds-val bds-val-wrap" : "bds-val"}>{txt(value)}</div>
      </div>
    </div>
  );
}
function Row({ label, value }) {
  return (
    <div className="bds-row">
      <div className="bds-row-label">{label}</div>
      <div className="bds-row-input"><div className="bds-val bds-val-wrap bds-val-tall">{txt(value)}</div></div>
    </div>
  );
}
const Tick = ({ on, round }) => (
  <span className={`bds-tick${round ? " bds-tick-round" : ""}${on ? " on" : ""}`}>{on ? "✓" : ""}</span>
);

export default function BreakdownSlipPaper({ row, onClose, showRetro = false, retroEdit = false,
                                             startSide = "front", onRetroChange }) {
  const { token, user } = useAuth();
  const isMaint = MAINT_SRC.includes(row.src);
  const [s, setS] = useState(null);
  const [err, setErr] = useState("");
  const [pdfBusy, setPdfBusy] = useState(false);
  const [pdfErr, setPdfErr] = useState("");
  const [videoOpen, setVideoOpen] = useState(false);
  const autoSrc = AUTO_SRC[row.src];
  const getPdf = async () => {
    setPdfBusy(true); setPdfErr("");
    const e = await downloadSlipPdf(row.src, row.id);
    if (e) setPdfErr(e);
    setPdfBusy(false);
  };

  useEffect(() => {
    if (!isMaint) return;
    api.get(`/api/breakdown-history/slip?src=${encodeURIComponent(row.src)}&id=${row.id}`, token)
      .then(setS).catch((e) => setErr(e?.message || "Could not load the slip"));
  }, [row.src, row.id, isMaint, token]);

  const d = isMaint ? (s || {}) : {
    zone: row.zone, line: row.line, machine_no: row.machine_no, machine_name: row.machine_name,
    slip_date: row.date, shift: row.shift, model_no: row.model, category: row.category,
    mc_down_time_minutes: row.down_min, problem_reported_by_production: row.problem,
    problem_observed_by_maintenance: row.observed, action_taken_on_problem: row.action,
    spares_used: row.spares, bd_attended_by: row.attended_by, line_leader_name: row.line_leader,
  };
  const rel = String(d.problem_related_to || (row.dept === "Toolroom" ? "tool_room" : "")).toLowerCase();
  const spares = parseSpares(d.spares).filter((sp) => Object.values(sp || {}).some((v) => txt(v)));
  const spareUsed = spares.length > 0 || !!txt(d.spares_used);
  const cat = String(d.category || "").trim().toUpperCase();
  const sc = STAGE_CLR[row.stage] || ["#f1f5f9", "#475569"];
  const loading = isMaint && !s && !err;

  // ── back side: retro check ──
  const withRetro = showRetro && isMaint;
  const [side, setSide] = useState(withRetro && startSide === "back" ? "back" : "front");
  const [rt, setRt] = useState(null);              // /api/bd-retro/one
  const [rtErr, setRtErr] = useState("");
  const [rtData, setRtData] = useState(null);
  const [rtDirty, setRtDirty] = useState(false);
  const [rtBusy, setRtBusy] = useState(false);
  const [rtMsg, setRtMsg] = useState(null);         // { ok, text }
  const [qaNote, setQaNote] = useState("");
  // 2026-11-28 (operator): every Approve gets a ✕ Reject with a reason — the in-charge's (back to
  // production) and Quality's (was "Send back"); both go to production, who correct and send again
  const [rtReject, setRtReject] = useState("");     // "" | "incharge" | "quality"
  const loadRetro = useCallback(() => {
    if (!withRetro) return;
    api.get(`/api/bd-retro/one?src=${encodeURIComponent(row.src)}&id=${row.id}`, token)
      .then((r) => { setRt(r); setRtData(r.data); setRtDirty(false); setRtErr(""); })
      .catch((e) => setRtErr(e?.message || "Could not load the retro check"));
  }, [withRetro, row.src, row.id, token]);
  useEffect(() => { loadRetro(); }, [loadRetro]);
  const rtStatus = rt?.retro?.status || "pending";
  const rtEditable = !!(retroEdit && rt?.can_fill && rt?.closed && ["pending", "draft", "returned"].includes(rtStatus));
  const rtCanSign = !!(retroEdit && rt?.can_sign && rtStatus === "submitted");
  // 2026-11-20 — admin may correct a sheet that is with Quality or signed (content
  // only; status and signatures stay).
  const rtAdminFix = !!(retroEdit && rt?.admin && rt?.closed && ["incharge", "approved", "submitted", "signed"].includes(rtStatus));
  const rtMiss = useMemo(() => retroMissing(rtData), [rtData]);
  const rtSignMiss = useMemo(() => retroMissing(rtData, true), [rtData]);
  const rtSigned = !!(rtData && rtData.inspected && rtData.inspected.sign_id);
  const rtCanApprove = !!(retroEdit && rt?.can_approve);
  const rtCanReject = !!(retroEdit && (rt?.can_reject || rt?.can_approve));
  const rtCanSendQ = !!(retroEdit && rt?.can_send_quality);
  const rtCall = async (method, path, body, okText) => {
    setRtBusy(true); setRtMsg(null);
    try {
      await api[method](`${path}?src=${encodeURIComponent(row.src)}&id=${row.id}`, body, token);
      setRtMsg({ ok: true, text: okText });
      loadRetro();
      if (onRetroChange) onRetroChange();
    } catch (e) {
      setRtMsg({ ok: false, text: e?.message || "Failed" });
    } finally {
      setRtBusy(false);
    }
  };
  // 2026-12-18 (operator: "Admin ko sign delete karne ka right dede"): the admin deletes the sheet's LAST sign
  // (rt.can_unsign: Sign (QA), then APPROVED BY, then INSPECTED BY) — the sheet goes back one step
  const RT_SIGN = { inspected: "INSPECTED BY", approved: "APPROVED BY", qa: "Sign (QA)" };
  const RT_AFTER = { qa: "The sheet goes back to Quality for the sign.", approved: "The sheet goes back to the in-charge for approval.",
                     inspected: "The sheet goes back to production to sign and send again." };
  const rtUnsignKey = retroEdit && rt?.closed && Object.prototype.hasOwnProperty.call(RT_SIGN, rt?.can_unsign || "") ? rt.can_unsign : "";
  const rtUnsign = async () => {
    const w = rtUnsignKey;
    if (!w || rtBusy) return;
    if (rtDirty) { setRtMsg({ ok: false, text: "Save the changes first, then delete the sign" }); return; }
    if (!window.confirm(`Delete the ${RT_SIGN[w]} sign of this retro check?\n\n${RT_AFTER[w]}`)) return;
    setRtBusy(true); setRtMsg(null);
    try {
      await api.delete(`/api/bd-retro/sign?src=${encodeURIComponent(row.src)}&id=${row.id}&which=${w}`, token);
      setRtMsg({ ok: true, text: `${RT_SIGN[w]} sign deleted` });
      loadRetro();
      if (onRetroChange) onRetroChange();
    } catch (e) {
      const m = e?.message || "Failed";
      if (!/Delete cancelled/i.test(m)) setRtMsg({ ok: false, text: m });
    } finally {
      setRtBusy(false);
    }
  };
  const rtDoReject = async (reason) => {
    const path = rtReject === "quality" ? "/api/bd-retro/return" : "/api/bd-retro/reject";
    await api.post(`${path}?src=${encodeURIComponent(row.src)}&id=${row.id}`, { note: reason }, token);
    setRtReject("");
    setRtMsg({ ok: true, text: "Rejected — it goes back to production with your reason" });
    loadRetro();
    if (onRetroChange) onRetroChange();
  };
  const close = () => {
    if (rtDirty && !window.confirm("The retro check has changes that are not saved. Close anyway?")) return;
    onClose();
  };
  const fmtTs = (v) => (v ? String(v).slice(0, 16).replace("T", " ") : "");

  return (
    // while the retro is being filled only × / Close close it (a stray tap lost the entries)
    <div onClick={retroEdit ? undefined : close} style={{ position: "fixed", inset: 0, background: "rgba(15,23,42,.55)", zIndex: 1000,
         display: "flex", alignItems: "flex-start", justifyContent: "center", overflowY: "auto", padding: "24px 12px" }}>
      <style>{BDS_CSS}</style>
      {/* 19-Nov (operator): the slip with its back side opens wider so the retro
          sheet's SPEC column shows in full; header = status tile only (no slip no., no ×) */}
      <div onClick={(e) => e.stopPropagation()} style={{ width: "100%", maxWidth: showRetro ? 1240 : 980, background: "#fff",
           borderRadius: 12, boxShadow: "0 20px 60px rgba(0,0,0,.35)", overflow: "hidden" }}>
        <div className="bds-letterhead">
          <div className="bds-logo">
            <img src="/logo.jpg" alt="logo" style={{ width: "70%", height: "70%", objectFit: "contain" }}
                 onError={(e) => { e.target.style.display = "none"; }} />
            <div className="bds-logo-sub">TOYOTA BOSHOKU</div>
          </div>
          <div className="bds-letter-title">
            <div className="bds-company">TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</div>
            <div className="bds-doc-title">BREAK DOWN SLIP</div>
          </div>
          {showRetro ? (
            <div className="bds-status" title="Status of this slip">
              <small className="bds-status-k">STATUS</small>
              <span style={{ background: sc[0], color: sc[1] }}>{row.stage_label}</span>
            </div>
          ) : (
            <div className="bds-status">
              <span style={{ background: sc[0], color: sc[1] }}>{row.stage_label}</span>
              <small>{SRC_LABEL[row.src] || row.src}</small>
            </div>
          )}
          {autoSrc && row.id && (
            <div className="bds-video-btn" onClick={() => setVideoOpen(true)}
                 title="Watch the camera clip of this breakdown">▶ Video</div>
          )}
          {!showRetro && autoSrc && row.id && <div className="bds-slip-id" title="Slip ID">{row.id}</div>}
          {!showRetro && <div className="bds-close-x" onClick={close} title="Close">×</div>}
        </div>
        {videoOpen && autoSrc && (
          <SlipVideo src={autoSrc} slipId={row.id} token={token}
                     title={`${autoSrc === "toolroom" ? "Tool Room" : "Maintenance"} slip #${row.id} · ${d.machine_no || d.line || ""}`}
                     onClose={() => setVideoOpen(false)} />
        )}

        {withRetro && (
          <div className="bds-sides">
            <button className={side === "front" ? "on" : ""} onClick={() => setSide("front")}>FRONT · Breakdown slip</button>
            <button className={side === "back" ? "on" : ""} onClick={() => setSide("back")}>
              BACK · Retro check
              {rt?.closed && <span className={`bds-rt-chip rt-${rtStatus}`}>{RT_LABEL[rtStatus] || rtStatus}</span>}
            </button>
          </div>
        )}

        {withRetro && side === "back" && (
          <div className="bds-body">
            {rtErr && <div style={{ padding: 14, color: "#b91c1c", fontWeight: 700 }}>{rtErr}</div>}
            {!rt && !rtErr && <div style={{ padding: 30, textAlign: "center", color: "#94a3b8" }}>Loading retro check…</div>}
            {rt && !rt.closed && (
              <div className="bds-rt-note">The retro check opens once maintenance / tool room have closed this slip.</div>
            )}
            {rt && rt.closed && <>
              {rtStatus === "returned" && rt.retro?.return_note && (
                <div className="bds-rt-note warn" data-rt-rejected>Rejected by {String(rt.retro.return_by || "Quality").toUpperCase()}
                  {rt.retro.return_at ? ` · ${fmtTs(rt.retro.return_at)}` : ""}: {rt.retro.return_note}
                  {rtEditable ? " — correct it, ✍ Sign and Send to In-charge again." : ""}</div>
              )}
              {rtStatus === "incharge" && (
                <div className="bds-rt-note" title={fmtTs(rt.retro?.prod_at)}>With the in-charge for approval · sent by {rt.retro?.prod_by || "production"}
                  {(rt.incharges || []).length ? ` · to ${rt.incharges.map((x) => String(x).toUpperCase()).join(", ")}` : ""}</div>
              )}
              {rtStatus === "approved" && (
                <div className="bds-rt-note ok">Approved by {String((rtData?.approved?.b || "").split(" · ")[0] || "the in-charge")}
                  {" "}— the in-charge sends it to Quality.</div>
              )}
              {rtStatus === "submitted" && (
                <div className="bds-rt-note" title={fmtTs(rt.retro?.prod_at)}>With Quality for sign · sent by {rt.retro?.prod_by || "production"}</div>
              )}
              {rtStatus === "signed" && (
                <div className="bds-rt-note ok">{/* 2026-12-18 (operator): no approval date / time */}Signed by Quality: {rt.retro?.qa_name}</div>
              )}
              {rtStatus === "pending" && !rtEditable && (
                <div className="bds-rt-note">Not filled yet.</div>
              )}
              <RetroSheet data={rtData} readOnly={!(rtEditable || rtAdminFix)} qaSigned={rtStatus === "signed"} locked={rt?.locked || []} modes={rt?.modes || null}
                          dashLock={!!rt?.dash_lock && rtEditable}
                          onChange={(v) => { setRtData(v); setRtDirty(true); setRtMsg(null); }} />
            </>}
          </div>
        )}

        <div className="bds-body" style={withRetro && side === "back" ? { display: "none" } : undefined}>
          {err && <div style={{ padding: 14, color: "#b91c1c", fontWeight: 700 }}>{err}</div>}
          {loading && <div style={{ padding: 30, textAlign: "center", color: "#94a3b8" }}>Loading slip…</div>}
          {!loading && !err && <>
            <div className="bds-grid bds-grid-3">
              <Cell label="ZONE" value={d.zone} />
              <Cell label="MACHINE NO." value={d.machine_no} />
              <Cell label="DATE" value={d.slip_date} />
              <Cell label="LINE" value={d.line} />
              <Cell label="SHIFT" value={d.shift} />
              <Cell label="LINE LEADER NAME" value={sheetName(d.line_leader_name)} />
              <Cell label="MACHINE OPERATOR NAME" value={d.machine_operator_name} />
              <Cell label="MACHINE NAME" value={d.machine_name} wrap />
              <Cell label="MODEL NO." value={d.model_no} />
              {/* 2026-12-24 — 9965 slip format (22-12) */}
              <Cell label="TOOL / JIG / FIXTURE NO. / POP RIVET GUN NO." k="tool_no" value={d.tool_no} />
              <div className="bds-cell bds-cell-blank" />
              <div className="bds-cell bds-cell-blank" />
            </div>

            <div className="bds-cat-head">
              <div>BREAK DOWN TYPE ( CATEGORY ) :-</div>
              <div className="bds-cat-tickdown">TICK DOWN<br />(✓)</div>
            </div>
            {[
              { code: "A", desc: "MACHINE OR LINE HAS STOPPED AND PRODUCTION LOSS DIRECTLY" },
              { code: "B", desc: "MACHINE RUNNING WITH PRODUCTION LOSS ( PRODUCTION EFFECTED )" },
              { code: "C", desc: "ADJUSTMENT" },
              { code: "D", desc: "NEW MACHINE TRIAL" },   // 2026-11-18 — same as the 9965 slip
            ].map((c) => (
              <div key={c.code} className="bds-cat-row">
                <div className="bds-cat-cell-code">{c.code} CATEGORY B/D :-</div>
                <div className="bds-cat-cell-desc">{c.desc}</div>
                <div className="bds-cat-cell-tick"><Tick on={cat === c.code} /></div>
              </div>
            ))}

            {/* 2 rows of 4, same as the 9965 slip (22-12-2026); FREQUENCY not shown (still saved) */}
            <div className="bds-grid bds-grid-3 bds-grid-time">
              <Cell label="B/D START TIME" value={d.bd_start_time} />
              <Cell label="B/D RECEIVED TIME" value={d.bd_received_time} />
              <Cell label="RESPONSE TIME ( MIN )" value={d.response_time_minutes} />
              <Cell label="B/D START DATE" value={d.bd_start_date} />
              <Cell label="B/D OK TIME" value={d.bd_ok_time} />
              <Cell label="M/C DOWN TIME ( MIN )" value={d.mc_down_time_minutes} />
              <Cell label="B/D END DATE" value={d.bd_end_date} />
              <div className="bds-cell" />
            </div>

            <Row label="PROBLEM REPORTED BY PRODUCTION" value={d.problem_reported_by_production} />

            <div className="bds-divider">TO BE FILLED BY MAINTENANCE/TOOL ROOM:-</div>
            <div className="bds-relto-row">
              <div className="bds-relto-label">PROBLEM RELATED TO ( PLEASE TICK ☑ )</div>
              <span className="bds-relto-opt"><Tick round on={rel.startsWith("maint")} /> MAINTENANCE</span>
              <span className="bds-relto-opt"><Tick round on={rel.includes("tool")} /> TOOL ROOM</span>
            </div>
            <div className="bds-relto-row">
              <div className="bds-relto-label">TYPE OF PROBLEM ( TICK ALL THAT APPLY )</div>
              <span className="bds-relto-opt"><Tick on={!!d.type_electrical} /> ELECTRICAL</span>
              <span className="bds-relto-opt"><Tick on={!!d.type_mechanical} /> MECHANICAL</span>
            </div>
            <Row label="ACTUAL PROBLEM OBSERVED BY MAINTENANCE / TOOL ROOM" value={d.problem_observed_by_maintenance} />
            <Row label="ACTION TAKEN ON PROBLEM" value={d.action_taken_on_problem} />
            <div className="bds-relto-row">
              <div className="bds-relto-label">SPARE USED ?</div>
              <span className="bds-relto-opt"><Tick round on={spareUsed} /> YES</span>
              <span className="bds-relto-opt"><Tick round on={!spareUsed && isMaint && row.stage === "COMPLETED"} /> NO</span>
            </div>
            {spareUsed && (
              <div className="bds-spares">
                <div className="bds-spares-head">🔧 SPARE DETAILS ( IF ANY )</div>
                {spares.length ? spares.map((sp, i) => (
                  <div key={i} className="bds-spare-row">
                    {[["spare_name", sp.manual ? "SUB CATEGORY" : "ISSUED SPARE"], ["spare_model_no", "MODEL NUMBER"],
                      ["spare_cnmm_no", "PART NO."], ["spare_qty", "QUANTITY"]].map(([k, l]) => (
                      <div key={k} className="bds-spare-cell">
                        <div className="bds-spare-lbl">{l}{spares.length > 1 && k === "spare_name" ? ` ${i + 1}` : ""}</div>
                        <div className="bds-val">{txt(sp[k])}</div>
                      </div>
                    ))}
                  </div>
                )) : <div className="bds-val bds-val-wrap" style={{ padding: "6px 10px" }}>{txt(d.spares_used)}</div>}
              </div>
            )}
            {/* SPARE USED = NO: the same spare table, one row of "-" (9965 format, 22-12) */}
            {!spareUsed && isMaint && row.stage === "COMPLETED" && (
              <div className="bds-spares">
                <div className="bds-spares-head">🔧 SPARE DETAILS ( IF ANY )</div>
                <div className="bds-spare-row">
                  {["ISSUED SPARE", "MODEL NUMBER", "PART NO.", "QUANTITY"].map((l) => (
                    <div key={l} className="bds-spare-cell">
                      <div className="bds-spare-lbl">{l}</div>
                      <div className="bds-val" style={{ textAlign: "center" }}>-</div>
                    </div>
                  ))}
                </div>
              </div>
            )}
            <Row label="B/D ATTENDED BY" value={d.bd_attended_by} />

            <div className="bds-sign-head">
              <div>PREPARED BY :-</div>
              <div>RECEIVED BY :-</div>
              <div>HANDOVER TO :-<br /><span className="bds-sign-sub">LINE LEADER / OPERATOR</span></div>
              <div>HANDOVER TO :-<br /><span className="bds-sign-sub">QUALITY ENGINEER</span></div>
            </div>
            <div className="bds-sign-grid">
              {["prepared_by_name", "received_by_name", "line_leader_operator_name", "quality_engineer_name"].map((k) => (
                <div key={k} className="bds-sign-cell">
                  <div className="bds-sign-line"><span>NAME :-</span><b>{txt(sheetName(d[k]))}</b></div>
                  {/* SIGN row: format only, like 9965 (22-12) — nothing filled or saved here */}
                  <div className="bds-sign-line"><span>SIGN :-</span><b className="bds-sign-blank" /></div>
                </div>
              ))}
            </div>

            <div className="bds-docfooter">
              FORMAT NO.:- {FOOTER.format_no}
              <span style={{ display: "inline-block", width: 28 }} />REV. NO.:- {FOOTER.rev_no}
              <span style={{ display: "inline-block", width: 20 }} />REV. DATE:- {FOOTER.rev_date}
            </div>
          </>}
        </div>
        {withRetro && side === "back" && rt?.closed && (rtEditable || rtCanSign || rtAdminFix || rtCanApprove || rtCanReject || rtCanSendQ || rtMsg || rtUnsignKey) && (
          <div className="bds-rt-actions">
            {rtUnsignKey && (
              <button type="button" className="bds-btn" data-delete="" data-rt-unsign={rtUnsignKey} disabled={rtBusy}
                      title={`Admin: delete the ${RT_SIGN[rtUnsignKey]} sign (only the last sign can be deleted)`}
                      style={{ display: "inline-flex", alignItems: "center", gap: 6 }} onClick={rtUnsign}>
                <TrashIcon size={14} /> Delete sign · {RT_SIGN[rtUnsignKey]}
              </button>
            )}
            {rtAdminFix && (
              <button className="bds-btn" style={{ background: "#7c3aed" }} disabled={rtBusy || !rtDirty}
                      title="Admin correction: saves the content; status and signatures stay as they are"
                      onClick={() => rtCall("put", "/api/bd-retro/one", { data: rtData }, "Saved (admin correction)")}>
                ✎ Save admin correction
              </button>
            )}
            {rtEditable && <>
              {!rtSigned && rtSignMiss.length > 0 && (
                <span className="bds-rt-miss">To sign, fill: {rtSignMiss.join(", ")}</span>
              )}
              {!rtSigned && rtSignMiss.length === 0 && !rt?.leader && (
                <span className="bds-rt-miss">No line leader in Shift Allocation for this line / shift: allocate the leader to sign.</span>
              )}
              <button className="bds-btn ghost" disabled={rtBusy || !rtDirty}
                      onClick={() => rtCall("put", "/api/bd-retro/one", { data: rtData }, "Saved")}>Save</button>
              {!rtSigned ? (
                <button className="bds-btn green" disabled={rtBusy || rtSignMiss.length > 0}
                        title={rtSignMiss.length ? `Fill first: ${rtSignMiss.join(", ")}`
                               : `Puts the line leader's sign${rt?.leader?.name ? ` (${String(rt.leader.name).toUpperCase()})` : ""} in INSPECTED BY`}
                        onClick={() => rtCall("post", "/api/bd-retro/leader-sign", { data: rtData }, "Signed by the line leader")}>
                  ✍ Sign{rt?.leader?.name ? ` (${String(rt.leader.name).toUpperCase()})` : ""}
                </button>
              ) : (
                <button className="bds-btn" disabled={rtBusy || rtMiss.length > 0}
                        title={rtMiss.length ? `Fill first: ${rtMiss.join(", ")}`
                               : `Send to the in-charge for approval${(rt?.incharges || []).length ? `: ${rt.incharges.map((x) => String(x).toUpperCase()).join(", ")}` : ""}`}
                        onClick={() => rtCall("post", "/api/bd-retro/to-incharge", { data: rtData }, "Sent to the in-charge")}>
                  Send to In-charge
                </button>
              )}
            </>}
            {rtCanReject && (
              <button className="bds-btn" style={{ background: "#fff", color: "#b91c1c", border: "1px solid #b91c1c" }} disabled={rtBusy}
                      data-rt-reject title="Send it back to production with a reason"
                      onClick={() => setRtReject("incharge")}>
                ✕ Reject
              </button>
            )}
            {rtCanApprove && (
              <button className="bds-btn green" disabled={rtBusy}
                      title="Puts your sign in APPROVED BY"
                      onClick={() => rtCall("post", "/api/bd-retro/approve", {}, "Approved — your sign is on the sheet")}>
                ✓ Approve
              </button>
            )}
            {rtCanSendQ && (
              <button className="bds-btn" disabled={rtBusy}
                      onClick={() => rtCall("post", "/api/bd-retro/to-quality", {}, "Sent to Quality")}>
                Send to Quality
              </button>
            )}
            {rtCanSign && <>
              <input className="bds-rt-input" value={qaNote} onChange={(e) => setQaNote(e.target.value)}
                     placeholder="Remark (optional)" />
              <button className="bds-btn" style={{ background: "#fff", color: "#b91c1c", border: "1px solid #b91c1c" }} disabled={rtBusy}
                      data-rt-reject title="Send it back to production with a reason"
                      onClick={() => setRtReject("quality")}>
                ✕ Reject
              </button>
              {/* 2026-11-26: no Name box — the sign is the logged-in Quality ID's own
                  (its uploaded signature, else its name), like the in-charge's Approve */}
              <button className="bds-btn green" disabled={rtBusy}
                      title={`Signs as ${(user && user.username) || "you"} (your signature from Admin → Users)`}
                      onClick={() => rtCall("post", "/api/bd-retro/sign", { note: qaNote }, "Signed — your sign is on the sheet")}>
                ✍ Sign as Quality
              </button>
            </>}
            {rtMsg && <span style={{ fontSize: 12.5, fontWeight: 700, color: rtMsg.ok ? "#15803d" : "#b91c1c" }}>{rtMsg.text}</span>}
          </div>
        )}
        {rtReject && (
          <RejectDialog title="Reject the retro check" what={`${row.line || ""} · slip #${row.id}`}
                        onCancel={() => setRtReject("")} onSubmit={rtDoReject} />
        )}
        <div className="bds-footer">
          {/* 22-12-2026 (operator): no "Submitted / Production filled" stamp on the slip or retro sheet */}
          <div />
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            {pdfErr && <span style={{ fontSize: 12, color: "#b91c1c", fontWeight: 700 }}>{pdfErr}</span>}
            {isMaint && (
              <button data-export onClick={getPdf} disabled={pdfBusy || loading || !!err} title="Download this slip as a PDF"
                style={{ background: "#2563eb", color: "#fff", border: "none", borderRadius: 8, padding: "8px 16px",
                         fontSize: 13, cursor: pdfBusy ? "wait" : "pointer", fontWeight: 700,
                         opacity: pdfBusy || loading || err ? 0.6 : 1 }}>
                {pdfBusy ? "Preparing…" : "⬇ Download PDF"}
              </button>
            )}
            {/* 2026-12-18 (operator: no double Close) — the slip's × (top corner) closes it; this one only when the
                × is not drawn (retro side shown) */}
            {showRetro && (
            <button onClick={close} style={{ background: "#fff", color: "#2563eb", border: "1px solid #bfdbfe",
                    borderRadius: 8, padding: "8px 16px", fontSize: 13, cursor: "pointer", fontWeight: 700 }}>Close</button>)}
          </div>
        </div>
      </div>
    </div>
  );
}

// The Toyota Boshoku BREAK DOWN SLIP CSS — same as the 9965 ClosureFormModal
// (and MES ProdBreakdownSlip), plus the lower-half blocks, read-only.
const BDS_CSS = `
  .bds-letterhead { display:flex; align-items:stretch; background:#fff; border-bottom:2px solid #0f172a; position:relative; }
  .bds-logo { width:120px; padding:8px 10px; border-right:1.5px solid #0f172a; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:2px; background:#fff; }
  .bds-logo img { max-height:56px; }
  .bds-logo-sub { font-size:8px; font-weight:700; color:#0f172a; letter-spacing:.05em; text-align:center; line-height:1.2; }
  .bds-letter-title { flex:1; padding:6px 12px; text-align:center; display:flex; flex-direction:column; justify-content:center; }
  .bds-company { font-size:18px; font-weight:800; color:#0f172a; letter-spacing:.04em; }
  .bds-doc-title { font-size:14px; font-weight:700; color:#0f172a; letter-spacing:.06em; margin-top:2px; }
  .bds-status { display:flex; flex-direction:column; align-items:center; justify-content:center; gap:4px; padding:6px 12px; border-left:1.5px solid #0f172a; }
  .bds-status span { font-size:11px; font-weight:800; padding:3px 10px; border-radius:99px; white-space:nowrap; }
  .bds-status small { font-size:10px; color:#64748b; font-weight:700; white-space:nowrap; }
  .bds-status small.bds-status-k { font-size:9.5px; letter-spacing:.12em; color:#475569; font-weight:800; }
  .bds-close-x { width:46px; cursor:pointer; display:flex; align-items:center; justify-content:center; font-size:30px; color:#64748b; border-left:1.5px solid #0f172a; font-family:Arial; line-height:1; }
  .bds-close-x:hover { background:#fee2e2; color:#dc2626; }
  .bds-video-btn { padding:0 16px; cursor:pointer; display:flex; align-items:center; gap:8px; font-size:12px; font-weight:700; color:#b91c1c; border-left:1.5px solid #0f172a; background:#fef2f2; letter-spacing:.04em; user-select:none; white-space:nowrap; font-family:'Barlow',sans-serif; }
  .bds-video-btn:hover { background:#fee2e2; color:#991b1b; }
  .bds-slip-id { padding:0 14px; display:flex; align-items:center; font-size:15px; font-weight:800; color:#0f172a; border-left:1.5px solid #0f172a; background:#f8fafc; font-family:'Barlow',sans-serif; white-space:nowrap; user-select:all; }
  @media print { .bds-video-btn, .bds-slip-id { display:none !important; } }
  .bds-body { padding:0; max-height:74vh; overflow-y:auto; background:#fff; font-family:'Barlow',sans-serif; color:#0f172a; font-size:11px; }
  .bds-grid { display:grid; border-top:1.5px solid #0f172a; border-left:1.5px solid #0f172a; }
  .bds-grid-3 { grid-template-columns: 1fr 1fr 1fr; }
  .bds-grid-time { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .bds-grid-time .bds-cell-label { min-width:0; flex:0 0 118px; width:118px; }
  .bds-cell { display:flex; align-items:stretch; border-right:1.5px solid #0f172a; border-bottom:1.5px solid #0f172a; min-height:36px; }
  .bds-cell-label { background:#f1f5f9; padding:6px 8px; font-size:10px; font-weight:800; color:#0f172a; letter-spacing:.02em; min-width:140px; display:flex; align-items:center; border-right:1px solid #cbd5e1; }
  .bds-cell-input { flex:1; padding:0; min-width:0; }
  .bds-val { padding:6px 10px; font-size:12px; font-weight:600; color:#0f172a; min-height:34px; display:flex; align-items:center; box-sizing:border-box; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .bds-val-wrap { white-space:pre-wrap; overflow-wrap:break-word; overflow:visible; line-height:1.35; }
  .bds-val-tall { min-height:60px; align-items:flex-start; font-weight:500; }
  .bds-cat-head { display:grid; grid-template-columns: 1fr 110px; background:#f1f5f9; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; padding:6px 10px; font-weight:800; font-size:11px; color:#0f172a; align-items:center; }
  .bds-cat-tickdown { text-align:center; font-size:9px; border-left:1px solid #cbd5e1; padding-left:8px; }
  .bds-cat-row { display:grid; grid-template-columns: 160px 1fr 110px; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; min-height:30px; }
  .bds-cat-cell-code { padding:6px 10px; font-weight:800; font-size:11px; background:#f8fafc; border-right:1px solid #cbd5e1; display:flex; align-items:center; }
  .bds-cat-cell-desc { padding:6px 10px; font-size:11px; color:#0f172a; border-right:1px solid #cbd5e1; display:flex; align-items:center; }
  .bds-cat-cell-tick { display:flex; align-items:center; justify-content:center; }
  .bds-tick { width:16px; height:16px; border:1.5px solid #475569; border-radius:3px; display:inline-flex; align-items:center; justify-content:center; font-size:12px; font-weight:900; color:#fff; background:#fff; box-sizing:border-box; }
  .bds-tick-round { border-radius:50%; }
  .bds-tick.on { background:#2563eb; border-color:#2563eb; }
  .bds-row { display:grid; grid-template-columns: 220px 1fr; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; min-height:60px; }
  .bds-row-label { padding:6px 10px; background:#f1f5f9; font-weight:800; font-size:10px; color:#0f172a; letter-spacing:.02em; border-right:1px solid #cbd5e1; display:flex; align-items:center; }
  .bds-row-input { padding:0; min-width:0; }
  .bds-divider { padding:6px 10px; background:#fee2e2; color:#991b1b; font-weight:800; font-size:11px; letter-spacing:.04em; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; border-bottom:1.5px solid #0f172a; }
  .bds-relto-row { display:flex; align-items:center; gap:24px; padding:8px 10px; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; font-size:11px; font-weight:700; flex-wrap:wrap; }
  .bds-relto-label { color:#0f172a; }
  .bds-relto-opt { display:flex; align-items:center; gap:6px; }
  .bds-spares { border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; }
  .bds-spares-head { padding:6px 10px; background:#f1f5f9; font-weight:800; font-size:10px; color:#0f172a; letter-spacing:.02em; border-bottom:1px solid #cbd5e1; }
  .bds-spare-row { display:flex; align-items:stretch; border-bottom:1px solid #cbd5e1; }
  .bds-spare-row:last-child { border-bottom:none; }
  .bds-spare-cell { flex:1 1 0; min-width:0; border-right:1px solid #cbd5e1; display:flex; flex-direction:column; }
  .bds-spare-cell:last-child { border-right:none; }
  .bds-spare-lbl { padding:3px 8px; background:#f1f5f9; font-weight:800; font-size:9px; color:#0f172a; letter-spacing:.02em; border-bottom:1px solid #cbd5e1; white-space:nowrap; }
  .bds-sign-head { display:grid; grid-template-columns: 1fr 1fr 1fr 1fr; background:#f1f5f9; padding:6px 10px; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; font-size:11px; font-weight:800; }
  .bds-sign-head > div { padding:0 6px; }
  .bds-sign-head .bds-sign-sub { font-size:9px; color:#475569; font-weight:700; }
  .bds-sign-grid { display:grid; grid-template-columns: 1fr 1fr 1fr 1fr; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; border-bottom:1.5px solid #0f172a; }
  .bds-sign-cell { padding:6px 8px; border-right:1px solid #cbd5e1; }
  .bds-sign-cell:last-child { border-right:none; }
  .bds-sign-line { display:flex; align-items:center; gap:6px; padding:3px 0; font-size:10px; font-weight:700; color:#0f172a; }
  .bds-sign-line span { min-width:42px; }
  .bds-sign-line b { flex:1; border-bottom:1px solid #94a3b8; padding:2px 4px; font-size:11px; font-weight:600; min-height:16px; }
  .bds-sign-line b.bds-sign-blank { min-height:22px; }
  .bds-cell[data-k="tool_no"] .bds-cell-label { width:150px; min-width:150px; max-width:150px; flex:0 0 150px; white-space:normal; line-height:1.25; }
  .bds-docfooter { text-align:center; font-size:11px; font-weight:700; color:#111827; padding:10px 6px 8px; letter-spacing:.02em; }
  .bds-footer { display:flex; align-items:center; justify-content:space-between; gap:14px; padding:12px 18px; background:#f8fafc; border-top:1px solid #e2e8f0; flex-wrap:wrap; }
  .bds-sides { display:flex; gap:0; border-bottom:1.5px solid #0f172a; background:#f8fafc; }
  .bds-sides button { flex:1; padding:9px 12px; border:none; border-right:1px solid #cbd5e1; background:transparent; cursor:pointer;
                      font-family:'Barlow',sans-serif; font-size:12.5px; font-weight:800; color:#475569; letter-spacing:.04em;
                      display:flex; align-items:center; justify-content:center; gap:8px; }
  .bds-sides button:last-child { border-right:none; }
  .bds-sides button.on { background:#fff; color:#0f172a; box-shadow:inset 0 -3px 0 #2563eb; }
  .bds-rt-chip { font-size:10.5px; font-weight:800; padding:2px 9px; border-radius:99px; background:#e2e8f0; color:#334155; letter-spacing:0; }
  .bds-rt-chip.rt-pending, .bds-rt-chip.rt-draft { background:#fef3c7; color:#b45309; }
  .bds-rt-chip.rt-returned { background:#fee2e2; color:#b91c1c; }
  .bds-rt-chip.rt-submitted { background:#dbeafe; color:#1d4ed8; }
  .bds-rt-chip.rt-incharge { background:#ede9fe; color:#6d28d9; }
  .bds-rt-chip.rt-approved { background:#ccfbf1; color:#0f766e; }
  .bds-rt-chip.rt-signed { background:#dcfce7; color:#15803d; }
  .bds-rt-note { margin:10px 10px 0; padding:8px 12px; border-radius:8px; background:#f1f5f9; color:#334155; font-size:12.5px; font-weight:700; }
  .bds-rt-note.warn { background:#fef2f2; color:#b91c1c; }
  .bds-rt-note.ok { background:#f0fdf4; color:#15803d; }
  .bds-rt-actions { display:flex; align-items:center; justify-content:flex-end; gap:10px; flex-wrap:wrap; padding:10px 18px;
                    border-top:1px solid #e2e8f0; background:#fff; }
  .bds-rt-miss { font-size:12px; color:#b45309; font-weight:600; margin-right:auto; }
  .bds-rt-input { flex:1 1 180px; max-width:280px; border:1px solid #cbd5e1; border-radius:8px; padding:7px 10px; font-size:13px; font-family:inherit; }
  .bds-btn { background:#2563eb; color:#fff; border:none; border-radius:8px; padding:8px 16px; font-size:13px; font-weight:700; cursor:pointer; }
  .bds-btn.ghost { background:#fff; color:#2563eb; border:1px solid #bfdbfe; }
  .bds-btn.green { background:#15803d; }
  .bds-btn:disabled { opacity:.5; cursor:not-allowed; }
  @media (max-width: 700px) {
    .bds-grid-3, .bds-grid-time { grid-template-columns: 1fr; }
    .bds-cell-blank { display:none; }
    .bds-cell-label { min-width:120px; }
    .bds-row { grid-template-columns: 1fr; }
    .bds-sign-head { display:none; }
    .bds-sign-grid { grid-template-columns: 1fr 1fr; }
    .bds-company { font-size:13px; }
  }
`;

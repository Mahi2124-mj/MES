// pages/ProdBreakdownSlip.jsx — Production Breakdown Slip (MES / :5656)
//   The ANDON auto-slip (generated on Maintenance_DX) reaches PRODUCTION here
//   first (PENDING_PRODUCTION). Production fills its half in the EXACT Toyota
//   Boshoku "BREAK DOWN SLIP" (TBDI/MAINT/F/001) format — same as 9965 — and
//   submits → PENDING_MAINTENANCE. Backed by /api/prod-breakdown-slips/*.
import { Fragment, useEffect, useState, useCallback, useRef, useMemo } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import SlipVideo from "../components/SlipVideo";
import RetroCheckList from "../components/RetroCheckList";
import ZoneLineChips from "../components/ZoneLineChips";
import { useZoneLine } from "../utils/zoneLine";
import DateInput from "../components/DateInput";

const slipZone = (r) => r.zone, slipLine = (r) => r.line;

const ageTxt = (d, t) => {
  if (!d) return "";
  const hhmm = /^\d{1,2}:\d{2}/.test(String(t || "")) ? String(t).slice(0, 5) : "00:00";
  const start = new Date(`${String(d).slice(0, 10)}T${hhmm}:00`);
  if (isNaN(start)) return "";
  const m = Math.max(0, Math.floor((Date.now() - start.getTime()) / 60000));
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h}h ago` : `${Math.floor(h / 24)}d ago`;
};

// production-editable fields on an AUTO slip (rest come from ANDON, locked)
const EDITABLE = new Set(["machine_no", "line_leader_name", "machine_operator_name", "model_no", "tool_no",
                          // frequency: read-only since 2026-10-08 (operator)
                          "category", "problem_reported_by_production",
                          "bd_attended_by"]);

// B/D ATTENDED BY is stored as one text column ("A, B").  Older slips were
// typed by hand with "/", "&" etc. between names, so split on those too.
const BD_ATTENDED_MAX = 160;   // maintenance_db column is VARCHAR(160)
const splitNames = (s) => [...new Set(String(s || "")
  .split(/\s*(?:,|\/|&|;|\n)\s*/).map(x => x.trim().toUpperCase()).filter(Boolean))];

export default function ProdBreakdownSlip() {
  const { token } = useAuth();
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [slip, setSlip] = useState(null);        // open slip (form data)
  const [videoOpen, setVideoOpen] = useState(false);   // ▶ Video of the open slip (2026-10-17)
  const [machines, setMachines] = useState([]);  // machine master for the slip's zone/line
  // 2026-09-17 — the leader + operator names and the leader's signature.
  // They used to be typed by hand on every slip even though the system already
  // knew them: the line leader from the shift allocation, the operators from
  // manpower allocation.  /api/leaders/slip-defaults returns both.
  const [leaderOpts, setLeaderOpts] = useState([]);   // [{id,name,signature_image}]
  const [signature,  setSignature]  = useState(null); // data URL of the picked leader
  // 2026-10-14 — the line leader Shift Allocation names for the slip's shift
  // (name + Employee Master signature); filled again on MACHINE NO. pick.
  const allocLeader = useRef(null);
  // 2026-10-08 — B/D ATTENDED BY options: the maintenance people on duty now
  // (attendance board, current shift).  MACHINE OPERATOR NAME comes from Shift
  // Allocation for the picked machine; autoOp remembers what WE filled so a
  // machine change replaces it but never a name the user typed.
  const [attendees, setAttendees] = useState({ shift: "", people: [] });
  const autoOp = useRef("");
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState(null);
  // 2026-11-19 — "Retro check" tab: the back side of every closed slip
  // (production fills, Quality signs).  A Quality-only login sees just that tab.
  // ?tab=retro opens the Retro check tab (Supervisor wall → Pending Tasks)
  const [tab, setTab] = useState(() => {
    try { return new URLSearchParams(window.location.search).get("tab") === "retro" ? "retro" : "slips"; }
    catch { return "slips"; }
  });
  // ?slip=<src>:<id> (Supervisor wall → Pending Tasks → Open): that slip opens by itself
  const urlSlip = useMemo(() => {
    try { return new URLSearchParams(window.location.search).get("slip") || ""; } catch { return ""; }
  }, []);
  const urlSlipDone = useRef(false);
  const [rtInfo, setRtInfo] = useState(null);       // { counts, can_fill, can_sign }
  const qualityOnly = !!(rtInfo && rtInfo.can_sign && !rtInfo.can_fill);
  useEffect(() => { if (qualityOnly) setTab("retro"); }, [qualityOnly]);

  const flash =(msg, kind = "ok") => { setToast({ msg, kind }); setTimeout(() => setToast(null), 3500); };

  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(await api.get("/api/prod-breakdown-slips/pending", token) || []); }
    catch (e) { flash("Load failed: " + (e.message || "error"), "err"); }
    finally { setLoading(false); }
  }, [token]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);

  // 2026-10-08 — ZONE / LINE buttons like Shift Compile, each with how many
  // slips are pending there.  Built from the pending list itself, so a button
  // appears only where something is pending; "" = all.
  // 2026-11-26: the chips are the shared ZoneLineChips (also on the Retro check tab and Awaiting Approval)
  const zf = useZoneLine(rows, slipZone, slipLine);
  const shown = rows.filter(zf.match);

  // Operator(s) Shift Allocation put on this machine for the slip's shift.
  const lookupOperator = useCallback(async (s, machineName, machineNo) => {
    if (!s || !String(machineName || machineNo || "").trim()) return [];
    const q = new URLSearchParams({ line: s.line || "", machine_name: machineName || "" });
    // 16-Nov-2026: the machine no. finds the Shift Allocation column exactly
    if (machineNo) q.set("machine_no", String(machineNo));
    const d0 = s.slip_date || s.bd_start_date;
    if (d0) q.set("date", String(d0).slice(0, 10));
    if (s.shift) q.set("shift", s.shift);
    if (s.bd_start_time) q.set("time", String(s.bd_start_time).slice(0, 5));
    try {
      const d = await api.get(`/api/prod-breakdown-slips/allocated-operator?${q}`, token);
      return Array.isArray(d?.operators) ? d.operators : [];
    } catch { return []; }
  }, [token]);

  // Fill MACHINE OPERATOR NAME unless the user typed their own name there.
  const applyOperator = (ops) => setSlip(s2 => {
    if (!s2) return s2;
    const cur = String(s2.machine_operator_name || "").trim();
    if (cur && cur !== autoOp.current) return s2;
    const next = ops.length ? ops.join(", ").toUpperCase() : (cur === autoOp.current ? "" : cur);
    autoOp.current = ops.length ? next : "";
    return { ...s2, machine_operator_name: next };
  });

  const open = async (r) => {
    // fetch the full slip (all fields) so the slip form is complete
    let t = r;
    try { t = await api.get(`/api/prod-breakdown-slips/${r.id}?src=${r.src}`, token); } catch {}
    autoOp.current = "";
    setSlip({ ...t, src: r.src });
    // on-duty people → B/D ATTENDED BY dropdown: the Tool Room's own attendance
    // for a Tool Room slip, the maintenance board otherwise
    setAttendees({ shift: "", people: [] });
    api.get(`/api/prod-breakdown-slips/attendees${r.src === "toolroom" ? "?dept=toolroom" : ""}`, token)
      .then(a => setAttendees({ shift: a?.shift || "", people: Array.isArray(a?.people) ? a.people : [] }))
      .catch(() => {});
    // ANDON usually sends the machine already → fill its operator straight away
    if (t.machine_name && !String(t.machine_operator_name || "").trim()) {
      lookupOperator(t, t.machine_name, t.machine_no).then(applyOperator);
    }
    // machine master for this (zone, line) → MACHINE NO. dropdown
    setMachines([]);
    try {
      const ms = await api.get(
        `/api/prod-breakdown-slips/machines?zone=${encodeURIComponent(t.zone || "")}&line=${encodeURIComponent(t.line || "")}`,
        token);
      setMachines(Array.isArray(ms) ? ms : []);
    } catch { setMachines([]); }

    // Fill the two names from the allocations, and load the signatures.
    // Anything already on the slip WINS — a slip that was filled in earlier is
    // never overwritten by today's allocation.
    setLeaderOpts([]); setSignature(null); allocLeader.current = null;
    if (!t.line_id) return;   // line not known to the MES — names stay manual
    try {
      // 2026-10-14 — t.line_id / alloc_date / alloc_shift now come from the
      // API (they were missing, so this lookup 422'd and never filled).
      const q = new URLSearchParams({ line_id: t.line_id });
      const day = t.alloc_date || t.slip_date;
      const sh  = t.alloc_shift || t.shift;
      if (day) q.set("date", String(day).slice(0, 10));
      if (sh)  q.set("shift", sh);
      const d = await api.get(`/api/leaders/slip-defaults?${q}`, token);
      const opts = d.leader_options || [];
      setLeaderOpts(opts);
      if (d.leader?.name)
        allocLeader.current = { name: String(d.leader.name).toUpperCase(),
                                sign: leaderSign(opts, d.leader.name) || d.leader.signature_image || null };
      // Leader from Shift Allocation unless the slip already names one; the
      // signature comes from Employee Master for whichever leader it is.
      const name = String(t.line_leader_name || "").trim() || d.leader?.name || "";
      if (name && !String(t.line_leader_name || "").trim())
        setSlip(s2 => (s2 && !String(s2.line_leader_name || "").trim()
                         ? { ...s2, line_leader_name: name.toUpperCase() } : s2));
      setSignature(leaderSign(opts, name) || d.leader?.signature_image || null);
    } catch { /* allocation missing is normal — leave the fields editable */ }
  };
  useEffect(() => {
    if (urlSlipDone.current || !urlSlip || tab !== "slips" || loading) return;
    const m = /^([A-Za-z_-]+):(\d+)$/.exec(urlSlip);
    if (!m) { urlSlipDone.current = true; return; }
    urlSlipDone.current = true;
    const r = rows.find(x => x.src === m[1] && String(x.id) === m[2]);
    if (r) zf.pick(r.zone, r.line);
    open(r || { id: Number(m[2]), src: m[1] });
  }, [urlSlip, tab, loading, rows]);           // eslint-disable-line react-hooks/exhaustive-deps


  // Picking (or typing) a leader stamps that leader's signature from Employee
  // Master straight away; a typed name that is no leader gets no signature.
  const leaderSign = (opts, name) => {
    const k = String(name || "").trim().toUpperCase();
    return k ? (opts.find(l => String(l.name || "").trim().toUpperCase() === k)?.signature_image || null) : null;
  };
  const onPickLeader = (name) => {
    setSignature(leaderSign(leaderOpts, name));
    setSlip(s2 => ({ ...s2, line_leader_name: name }));
  };
  const set = (k) => (v) => setSlip(s => ({ ...s, [k]: v }));
  // picking a MACHINE NO. auto-fills MACHINE NAME (like the 9965 form),
  // MACHINE OPERATOR NAME from Shift Allocation for that machine, and — if
  // still empty — the shift's LINE LEADER with their signature.  Both stay
  // editable: a typed name is never overwritten.
  const onPickMachine = (mno) => {
    const hit = machines.find(m => String(m.machine_no) === String(mno));
    const L = allocLeader.current;
    setSlip(s => ({ ...s, machine_no: mno, machine_name: hit ? hit.machine_name : s.machine_name,
                    ...(L && !String(s.line_leader_name || "").trim() ? { line_leader_name: L.name } : {}) }));
    if (L && !String(slip?.line_leader_name || "").trim()) setSignature(L.sign);
    if (hit?.machine_name && slip) lookupOperator(slip, hit.machine_name, hit.machine_no).then(applyOperator);
  };

  const submit = async () => {
    if (!slip) return;
    if (!String(slip.problem_reported_by_production || "").trim()) { flash("PROBLEM REPORTED BY PRODUCTION zaroori hai", "err"); return; }
    setSaving(true);
    try {
      await api.post(`/api/prod-breakdown-slips/${slip.id}/submit`,
        { src: slip.src || "maintenance", production_data: {
          machine_no: slip.machine_no,
          machine_name: slip.machine_name,
          line_leader_name: slip.line_leader_name,
          machine_operator_name: slip.machine_operator_name,
          model_no: slip.model_no,
          tool_no: slip.tool_no || "",          // optional (9965 format, 22-12)
          category: slip.category,
          frequency: Number(slip.frequency) || 1,
          problem_reported_by_production: slip.problem_reported_by_production,
          bd_attended_by: slip.bd_attended_by,
        } }, token);
      flash("Submitted ✓ — maintenance ko bhej diya");
      setSlip(null); await load();
    } catch (e) { flash("Submit failed: " + (e.message || "error"), "err"); }
    finally { setSaving(false); }
  };

  const ed = (k) => EDITABLE.has(k);

  // Required-field gate — same as 9965: Submit enables only when EVERY
  // editable production field is filled. (frequency defaults to 1; times/dates
  // are ANDON-locked so they don't gate.)
  const REQUIRED = ["machine_no", "line_leader_name", "machine_operator_name",
                    "model_no", "category", "problem_reported_by_production",
                    "bd_attended_by"];
  const missing = slip ? REQUIRED.filter(k => !String(slip[k] ?? "").trim())
                         : [];   // frequency is read-only (saved as the slip's value, else 1) — no gate
  // Fill window: 3 h after its shift ends the slip is locked for everyone but
  // admin (2026-10-31; the server refuses it too).
  const lockedOut = !!slip && slip.can_fill === false;
  const complete = !!slip && missing.length === 0 && !lockedOut;
  const LBL = { machine_no: "MACHINE NO.", line_leader_name: "LINE LEADER NAME",
                machine_operator_name: "MACHINE OPERATOR NAME", model_no: "MODEL NO.",
                category: "CATEGORY", problem_reported_by_production: "PROBLEM REPORTED BY PRODUCTION",
                frequency: "FREQUENCY", bd_attended_by: "B/D ATTENDED BY" };

  return (
    <div style={{ padding: "18px 22px 60px", color: "#0f172a" }}>
      <PageTopbar leading="Production" accent="Breakdown Slip" />

      <div style={{ display: "flex", gap: 8, margin: "14px 0 4px", flexWrap: "wrap" }}>
        {!qualityOnly && (
          <button onClick={() => setTab("slips")} style={tabBtn(tab === "slips")}>
            Breakdown slips <span style={badge(tab === "slips")}>{rows.length}</span>
          </button>
        )}
        <button onClick={() => setTab("retro")} style={tabBtn(tab === "retro")}>
          Retro check <span style={badge(tab === "retro")}>
            {rtInfo ? (qualityOnly ? rtInfo.counts.quality : rtInfo.counts.production) : "…"}
          </span>
        </button>
      </div>

      <div style={{ display: tab === "retro" ? "block" : "none" }}>
        <RetroCheckList token={token} active={tab === "retro"} onInfo={setRtInfo} openKey={tab === "retro" ? urlSlip : ""} />
      </div>

      {tab === "slips" && (<>
      <div style={{ display: "flex", alignItems: "center", gap: 10, margin: "14px 0 10px" }}>
        <span style={{ fontWeight: 800, fontSize: 15 }}>Pending — production to fill</span>
        <span style={{ background: rows.length ? "#fee2e2" : "#dcfce7", color: rows.length ? "#b91c1c" : "#15803d",
          borderRadius: 999, padding: "2px 12px", fontSize: 13, fontWeight: 700 }}>{rows.length}</span>
        <button onClick={load} style={{ ...btnGhost, marginLeft: "auto" }}>↻ Refresh</button>
      </div>

      {/* ZONE / LINE buttons (like Shift Compile) — pending count on each */}
      <ZoneLineChips f={zf} />

      <div style={{ border: "1px solid #e5e7eb", borderRadius: 14, background: "#fff", overflow: "hidden", maxWidth: 900 }}>
        {loading && <div style={{ padding: 16, color: "#94a3b8" }}>Loading…</div>}
        {!loading && rows.length === 0 &&
          <div style={{ padding: 16, color: "#94a3b8" }}>Koi pending breakdown slip nahi. 👍</div>}
        {shown.map(r => (
          <div key={`${r.src}-${r.id}`} onClick={() => open(r)}
            style={{ padding: "12px 14px", borderTop: "1px solid #eef2f7", cursor: "pointer",
              borderLeft: `4px solid ${r.src === "toolroom" ? "#b45309" : "#0e7490"}` }}>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
              <b style={{ fontSize: 14 }}>#{r.id} · {r.line} <span style={{ color: "#94a3b8", fontWeight: 500 }}>· {r.machine_no || "—"}</span></b>
              <span style={{ fontSize: 12, color: "#dc2626", fontWeight: 600 }}>{ageTxt(r.bd_start_date, r.bd_start_time)}</span>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 5, fontSize: 12, color: "#475569" }}>
              <span style={{ background: r.src === "toolroom" ? "#fffbeb" : "#ecfeff", color: r.src === "toolroom" ? "#b45309" : "#0e7490",
                borderRadius: 999, padding: "1px 9px", fontWeight: 700 }}>{r.src === "toolroom" ? "Tool Room" : "Maintenance"}</span>
              <span>{r.zone}</span>{r.model_no && <span>· {r.model_no}</span>}
              <span>· start {String(r.bd_start_time || "").slice(0, 5)}</span>
              {r.mc_down_time_minutes != null && <span>· down {r.mc_down_time_minutes}m</span>}
              {r.locked && (
                <span title={`Fill window closed ${String(r.fill_deadline || "").replace("T", " ")}`}
                  style={{ background: "#fef2f2", color: "#b91c1c", border: "1px solid #fecaca",
                    borderRadius: 999, padding: "1px 9px", fontWeight: 700 }}>
                  🔒 Locked
                </span>
              )}
            </div>
          </div>
        ))}
      </div>
      </>)}

      {/* ── SLIP MODAL — exact Toyota Boshoku BREAK DOWN SLIP format ── */}
      {/* 2026-11-03 — closes only with × or Cancel: a stray tap outside the slip
          used to close it and lose what was typed (app + website). */}
      {slip && (
        <div style={{ position: "fixed", inset: 0, background: "rgba(15,23,42,.55)",
          backdropFilter: "blur(2px)", zIndex: 9000, display: "flex", alignItems: "flex-start",
          justifyContent: "center", overflowY: "auto", padding: "24px 12px" }}>
          <div className="bds-modal" onClick={e => e.stopPropagation()} style={{ width: "100%", maxWidth: 980,
            background: "#fff", borderRadius: 12, boxShadow: "0 20px 60px rgba(0,0,0,.35)", overflow: "hidden" }}>
            {/* letterhead */}
            <div className="bds-letterhead">
              {/* 2026-10-09 — the real company logo (same file and markup as the
                  Breakdown History slip view); the red "TB" text was a stand-in. */}
              <div className="bds-logo">
                <img src="/logo.jpg" alt="Toyota Boshoku"
                     style={{ width: "70%", height: "70%", maxHeight: 56, objectFit: "contain" }}
                     onError={(e) => { e.currentTarget.style.display = "none"; }} />
                <div className="bds-logo-sub">TOYOTA BOSHOKU</div>
              </div>
              <div className="bds-letter-title">
                <div className="bds-company">TOYOTA BOSHOKU DEVICE INDIA PVT. LTD.</div>
                <div className="bds-doc-title">BREAK DOWN SLIP</div>
              </div>
              {/* 2026-10-17 — as on the 9965 slip: the camera clip of this
                  breakdown (loads only on click) and the slip ID (the clip's file
                  name starts with it). */}
              {slip.id && (
                <div className="bds-video-btn" onClick={() => setVideoOpen(true)}
                     title="Watch the camera clip of this breakdown">▶ Video</div>
              )}
              {slip.id && <div className="bds-slip-id" title="Slip ID">{slip.id}</div>}
              <div className="bds-close-x" onClick={() => { setVideoOpen(false); setSlip(null); }} title="Close">×</div>
            </div>
            {videoOpen && slip.id && (
              <SlipVideo src={slip.src} slipId={slip.id} token={token} machineNo={slip.machine_no}
                         title={`${slip.src === "toolroom" ? "Tool Room" : "Maintenance"} slip #${slip.id} · ${slip.machine_no || slip.line || ""}`}
                         onClose={() => setVideoOpen(false)} />
            )}

            <div className="bds-body">
              {/* header grid 3×3 */}
              <div className="bds-grid bds-grid-3">
                <Cell label="ZONE" value={slip.zone} readOnly />
                <Cell label="MACHINE NO." value={slip.machine_no} readOnly={!ed("machine_no")}
                  options={ed("machine_no") ? machines.map(m => m.machine_no).filter(Boolean) : undefined}
                  onChange={onPickMachine} />
                <Cell label="DATE" type="date" value={slip.slip_date} readOnly />
                <Cell label="LINE" value={slip.line} readOnly />
                <Cell label="SHIFT" value={slip.shift} readOnly />
                {/* 2026-10-14 — auto-filled from Shift Allocation as soon as a
                    MACHINE NO. is picked; plain text, so any name can be typed */}
                <Cell label="LINE LEADER NAME" value={slip.line_leader_name}
                  readOnly={!ed("line_leader_name")} onChange={onPickLeader} />
                <Cell label="MACHINE OPERATOR NAME" value={slip.machine_operator_name}
                  readOnly={!ed("machine_operator_name")} onChange={set("machine_operator_name")} />
                <Cell label="MACHINE NAME" wrap value={slip.machine_name} readOnly />
                <Cell label="MODEL NO." value={slip.model_no} readOnly={!ed("model_no")} onChange={set("model_no")} />
                {/* 2026-12-24 — 9965 slip format (22-12): optional, an empty value never blocks Submit */}
                <Cell label="TOOL / JIG / FIXTURE NO. / POP RIVET GUN NO." k="tool_no" value={slip.tool_no}
                  readOnly={!ed("tool_no")} onChange={set("tool_no")} />
                <div className="bds-cell bds-cell-blank" />
                <div className="bds-cell bds-cell-blank" />
              </div>

              {/* The leader's signature, stamped as soon as a leader is picked.
                  Nothing is shown when that leader has not uploaded one — an
                  empty box is honest, a placeholder scribble would not be. */}
              <div style={{ display: "flex", alignItems: "center", gap: 12,
                            padding: "6px 2px", borderBottom: "1px solid #e2e8f0" }}>
                <div className="bds-cell-label" style={{ minWidth: 150 }}>
                  LINE LEADER SIGN :-
                </div>
                {signature ? (
                  <img src={signature} alt="leader signature"
                       style={{ height: 46, maxWidth: 240, objectFit: "contain" }} />
                ) : (
                  <span style={{ fontSize: 12, color: "#94a3b8" }}>
                    {!slip.line_leader_name
                      ? "Select a leader to show the signature"
                      : leaderOpts.some(l => String(l.name || "").trim().toUpperCase()
                                             === String(slip.line_leader_name).trim().toUpperCase())
                        ? "No signature uploaded for this leader (Employee Master → Leaders)"
                        : "Not a leader in Employee Master — no signature"}
                  </span>
                )}
              </div>

              {/* category */}
              <div className="bds-cat-head">
                <div>BREAK DOWN TYPE ( CATEGORY ) :-</div>
                <div className="bds-cat-tickdown">TICK DOWN<br />(✓)</div>
              </div>
              {/* 2026-10-27 — third category C = Adjustment (operator); B no longer
                  carries "( ADJUSTMENT )". */}
              {[{ code: "A", desc: "MACHINE OR LINE HAS STOPPED AND PRODUCTION LOSS DIRECTLY" },
                { code: "B", desc: "MACHINE RUNNING WITH PRODUCTION LOSS ( PRODUCTION EFFECTED )" },
                { code: "C", desc: "ADJUSTMENT" },
                // 2026-11-18 — D added on the 9965 slip: kept on record only,
                // not a breakdown (9965 leaves it out of KPI / CAPA).
                { code: "D", desc: "NEW MACHINE TRIAL" }].map(c => (
                <div key={c.code} className="bds-cat-row">
                  <div className="bds-cat-cell-code">{c.code} CATEGORY B/D :-</div>
                  <div className="bds-cat-cell-desc">{c.desc}</div>
                  <div className="bds-cat-cell-tick">
                    <input type="checkbox" disabled={!ed("category")}
                      checked={String(slip.category || "").trim() === c.code}
                      onChange={e => set("category")(e.target.checked ? c.code : "")} />
                  </div>
                </div>
              ))}

              {/* time + date grid: 2 rows of 4, same as the 9965 slip (22-12-2026).
                  FREQUENCY is not shown but still saved. */}
              <div className="bds-grid bds-grid-3 bds-grid-time">
                <Cell label="B/D START TIME" type="time" value={slip.bd_start_time} readOnly />
                <Cell label="B/D RECEIVED TIME" type="time" value={slip.bd_received_time} readOnly />
                <Cell label="RESPONSE TIME ( MIN )" type="number" value={slip.response_time_minutes} readOnly />
                <Cell label="B/D START DATE" type="date" value={slip.bd_start_date} readOnly />
                <Cell label="B/D OK TIME" type="time" value={slip.bd_ok_time} readOnly />
                <Cell label="M/C DOWN TIME ( MIN )" type="number" value={slip.mc_down_time_minutes} readOnly />
                <Cell label="B/D END DATE" type="date" value={slip.bd_end_date} readOnly />
                <div />
              </div>

              {/* problem reported by production */}
              <Row label="PROBLEM REPORTED BY PRODUCTION" value={slip.problem_reported_by_production}
                readOnly={!ed("problem_reported_by_production")} onChange={set("problem_reported_by_production")} />

              {/* B/D ATTENDED BY — filled by production now, picked from the
                  maintenance people on duty this shift (several allowed). */}
              <AttendPicker value={slip.bd_attended_by} people={attendees.people}
                shift={attendees.shift} readOnly={!ed("bd_attended_by")}
                onChange={set("bd_attended_by")} />

              <div className="bds-divider">TO BE FILLED BY MAINTENANCE / TOOL ROOM :-</div>
            </div>

            {slip.locked && (
              <div style={{ padding: "10px 16px", borderTop: "1.5px solid #0f172a",
                background: lockedOut ? "#fef2f2" : "#fffbeb",
                color: lockedOut ? "#b91c1c" : "#92400e", fontSize: 13, fontWeight: 700 }}>
                🔒 Fill window closed {String(slip.fill_deadline || "").replace("T", " ")} (3 h after the shift ended).
                {lockedOut ? " This slip is locked." : " You are filling it as admin."}
              </div>
            )}
            {/* actions — Submit disabled till EVERY field filled (like 9965) */}
            <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap",
              padding: "14px 16px", borderTop: "1.5px solid #0f172a", background: "#f8fafc" }}>
              <button onClick={submit} disabled={saving || !complete}
                style={{ ...btnPrimary, opacity: (saving || !complete) ? 0.5 : 1,
                  cursor: (saving || !complete) ? "not-allowed" : "pointer" }}
                title={complete ? "" : "Saare fields bharo tabhi submit hoga (9965 jaisa)"}>
                {saving ? "Submitting…" : "Submit → Maintenance"}
              </button>
              <button onClick={() => setSlip(null)} style={btnGhost}>Cancel</button>
              {!complete && missing.length > 0 && (
                <span style={{ fontSize: 12, color: "#b45309", fontWeight: 700 }}>
                  Baaki bharein: {missing.map(k => LBL[k] || k).join(", ")}
                </span>
              )}
            </div>
          </div>
          <style>{BDS_CSS}</style>
        </div>
      )}

      {toast && (
        <div style={{ position: "fixed", bottom: 24, left: "50%", transform: "translateX(-50%)",
          background: toast.kind === "err" ? "#dc2626" : "#16a34a", color: "#fff", padding: "10px 18px",
          borderRadius: 10, fontWeight: 600, boxShadow: "0 6px 20px rgba(0,0,0,.18)", zIndex: 9500 }}>{toast.msg}</div>
      )}
    </div>
  );
}

// ── BdsCell / BdsRow — copied from the 9965 ClosureFormModal ──────────────
function Cell({ label, value, type = "text", readOnly, onChange, wrap, options, k }) {
  const up = (v) => (type === "text" && typeof v === "string" ? v.toUpperCase() : v);
  return (
    <div className="bds-cell" data-k={k}>
      <div className="bds-cell-label">{label} :-</div>
      <div className="bds-cell-input">
        {options?.length ? (
          <select value={value || ""} disabled={readOnly}
            onChange={(e) => onChange?.(e.target.value)}
            style={{ width: "100%", height: "100%", minHeight: 34, padding: "6px 10px", boxSizing: "border-box",
              border: "none", background: "transparent", font: "inherit", fontSize: 12, fontWeight: 600,
              color: "#0f172a", outline: "none", cursor: readOnly ? "default" : "pointer" }}>
            <option value="">— select —</option>
            {options.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
        ) : wrap ? (
          <div style={{ padding: "6px 10px", fontSize: 12, fontWeight: 600, color: "#0f172a", lineHeight: 1.35,
            whiteSpace: "normal", overflowWrap: "anywhere", display: "flex", alignItems: "center", minHeight: 34,
            minWidth: 0 }}>
            {/* 2026-11-17 — a line break may come after each "_", so a long
                machine name wraps at its words, never stretching the sheet */}
            <span>{String(value ?? "").split("_").map((p, i, a) =>
              i < a.length - 1 ? <Fragment key={i}>{p}_<wbr /></Fragment> : <Fragment key={i}>{p}</Fragment>)}</span>
          </div>
        ) : type === "date" ? (
          <DateInput value={value ?? ""} disabled={readOnly} style={{ width: "100%" }}
            onChange={(e) => onChange?.(e.target.value)} />
        ) : (
          <input type={type} value={value ?? ""} disabled={readOnly}
            onChange={(e) => onChange?.(up(e.target.value))} />
        )}
      </div>
    </div>
  );
}
function Row({ label, value, readOnly, onChange }) {
  return (
    <div className="bds-row">
      <div className="bds-row-label">{label}</div>
      <div className="bds-row-input">
        <textarea value={value || ""} disabled={readOnly} rows={2}
          onChange={(e) => onChange?.(e.target.value.toUpperCase())} />
      </div>
    </div>
  );
}

// B/D ATTENDED BY — several names.  The dropdown lists the maintenance people
// on duty this shift (attendance board); a name that is not on the board (e.g.
// Tool Room) can still be typed and added.  Stored as "NAME1, NAME2".
function AttendPicker({ value, people, shift, readOnly, onChange }) {
  const picked = splitNames(value);
  const [typed, setTyped] = useState("");
  const [warn, setWarn] = useState("");
  const add = (name) => {
    const v = String(name || "").trim().toUpperCase();
    if (!v || picked.includes(v)) return;
    const next = [...picked, v].join(", ");
    if (next.length > BD_ATTENDED_MAX) { setWarn(`Too many names (max ${BD_ATTENDED_MAX} characters).`); return; }
    setWarn("");
    onChange(next);
  };
  const remove = (name) => { setWarn(""); onChange(picked.filter(n => n !== name).join(", ")); };
  const options = (people || []).map(p => String(p.name || "").trim().toUpperCase())
                                .filter(n => n && !picked.includes(n));
  const chip = { display: "inline-flex", alignItems: "center", gap: 6, background: "#e0f2fe",
    color: "#075985", border: "1px solid #7dd3fc", borderRadius: 999, padding: "3px 6px 3px 10px",
    fontSize: 12, fontWeight: 700 };
  const ctl = { border: "1px solid #cbd5e1", borderRadius: 6, padding: "5px 8px", fontSize: 12,
    fontWeight: 600, fontFamily: "inherit", color: "#0f172a", background: "#fff" };
  return (
    <div className="bds-row">
      <div className="bds-row-label" style={{ flexDirection: "column", alignItems: "flex-start", justifyContent: "center", gap: 2 }}>
        <span>B/D ATTENDED BY</span>
        {!readOnly && shift && (
          <span style={{ fontSize: 9, fontWeight: 600, color: "#64748b" }}>On duty now: {shift} shift</span>
        )}
      </div>
      <div className="bds-row-input" style={{ display: "flex", flexWrap: "wrap", alignItems: "center",
        gap: 6, padding: "6px 10px" }}>
        {picked.map(n => (
          <span key={n} style={chip}>
            {n}
            {!readOnly && (
              <button type="button" onClick={() => remove(n)} title="Remove"
                style={{ border: "none", background: "transparent", color: "#0369a1", cursor: "pointer",
                  fontSize: 14, fontWeight: 800, lineHeight: 1, padding: "0 2px" }}>×</button>
            )}
          </span>
        ))}
        {!readOnly && (
          <>
            <select value="" onChange={e => add(e.target.value)} style={{ ...ctl, cursor: "pointer" }}
              disabled={!options.length}>
              <option value="">{options.length ? "+ Select name" : "No one else on duty"}</option>
              {options.map(n => <option key={n} value={n}>{n}</option>)}
            </select>
            <input value={typed} placeholder="Other name"
              onChange={e => setTyped(e.target.value.toUpperCase())}
              onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); add(typed); setTyped(""); } }}
              style={{ ...ctl, width: 140 }} />
            <button type="button" onClick={() => { add(typed); setTyped(""); }} disabled={!typed.trim()}
              style={{ ...ctl, cursor: typed.trim() ? "pointer" : "not-allowed", color: "#2563eb" }}>Add</button>
          </>
        )}
        {readOnly && !picked.length && <span style={{ color: "#94a3b8", fontSize: 12 }}>—</span>}
        {warn && <span style={{ fontSize: 11, color: "#b91c1c", fontWeight: 700 }}>{warn}</span>}
      </div>
    </div>
  );
}

// ZONE / LINE pills — same look as Shift Compile; the count badge is red while
// anything is pending there.
const badge = (on) => ({ background: on ? "#fff" : "#fee2e2", color: on ? "#1d4ed8" : "#b91c1c",
  borderRadius: 999, padding: "0 8px", fontSize: 12, fontWeight: 800, lineHeight: "20px", minWidth: 20,
  textAlign: "center" });
// 2026-11-19 — page tabs: Breakdown slips | Retro check
const tabBtn = (on) => ({ background: on ? "#0f172a" : "#fff", color: on ? "#fff" : "#334155",
  border: `1.5px solid ${on ? "#0f172a" : "#cbd5e1"}`, borderRadius: 10, padding: "9px 18px",
  fontSize: 14.5, fontWeight: 800, cursor: "pointer", display: "inline-flex", alignItems: "center", gap: 8 });

const btnPrimary ={ background: "#2563eb", color: "#fff", border: "1px solid #2563eb", borderRadius: 8,
  padding: "10px 20px", fontSize: 14, fontWeight: 700, cursor: "pointer" };
const btnGhost = { background: "#fff", color: "#2563eb", border: "1px solid #bfdbfe", borderRadius: 8,
  padding: "8px 14px", fontSize: 13, cursor: "pointer", fontWeight: 600 };

// ── the Toyota Boshoku BREAK DOWN SLIP CSS (from 9965) ────────────────────
const BDS_CSS = `
  .bds-letterhead { display:flex; align-items:stretch; background:#fff; border-bottom:2px solid #0f172a; position:relative; }
  .bds-logo { width:120px; padding:8px 10px; border-right:1.5px solid #0f172a; display:flex; flex-direction:column; align-items:center; gap:2px; background:#fff; }
  .bds-logo-tb { font-family:'Barlow Condensed',sans-serif; font-size:34px; font-weight:900; color:#dc2626; line-height:1; }
  .bds-logo-sub { font-size:8px; font-weight:700; color:#0f172a; letter-spacing:.05em; text-align:center; line-height:1.2; }
  .bds-letter-title { flex:1; padding:6px 12px; text-align:center; display:flex; flex-direction:column; justify-content:center; }
  .bds-company { font-size:18px; font-weight:800; color:#0f172a; letter-spacing:.04em; }
  .bds-doc-title { font-size:14px; font-weight:700; color:#0f172a; letter-spacing:.06em; margin-top:2px; }
  .bds-close-x { width:46px; cursor:pointer; display:flex; align-items:center; justify-content:center; font-size:30px; color:#64748b; border-left:1.5px solid #0f172a; font-family:Arial; line-height:1; }
  .bds-close-x:hover { background:#fee2e2; color:#dc2626; }
  .bds-video-btn { padding:0 16px; cursor:pointer; display:flex; align-items:center; gap:8px; font-size:12px; font-weight:700; color:#b91c1c; border-left:1.5px solid #0f172a; background:#fef2f2; letter-spacing:.04em; user-select:none; white-space:nowrap; font-family:'Barlow',sans-serif; }
  .bds-video-btn:hover { background:#fee2e2; color:#991b1b; }
  .bds-slip-id { padding:0 14px; display:flex; align-items:center; font-size:15px; font-weight:800; color:#0f172a; border-left:1.5px solid #0f172a; background:#f8fafc; font-family:'Barlow',sans-serif; white-space:nowrap; user-select:all; }
  @media print { .bds-video-btn, .bds-slip-id { display:none !important; } }
  .bds-body { padding:0; max-height:74vh; overflow-y:auto; background:#fff; font-family:'Barlow',sans-serif; color:#0f172a; font-size:11px; }
  .bds-grid { display:grid; border-top:1.5px solid #0f172a; border-left:1.5px solid #0f172a; }
  /* 2026-11-17 (operator: "machine no select karte hi sheet ka alignment kharab")
     minmax(0,1fr): three EQUAL columns whatever the text.  Plain 1fr could not
     shrink below its longest word, so LOWER_RAIL_GREASING_AND_QR_PRINTING
     widened the middle column and pushed DATE / LEADER / MODEL off the panel. */
  .bds-grid-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .bds-cell[data-k="tool_no"] .bds-cell-label { width:150px; min-width:150px; max-width:150px; flex:0 0 150px; white-space:normal; line-height:1.25; }
  .bds-cell { display:flex; align-items:stretch; border-right:1.5px solid #0f172a; border-bottom:1.5px solid #0f172a; min-height:36px; }
  .bds-cell-label { background:#f1f5f9; padding:6px 8px; font-size:10px; font-weight:800; color:#0f172a; letter-spacing:.02em; min-width:140px; display:flex; align-items:center; border-right:1px solid #cbd5e1; }
  .bds-cell-input { flex:1; padding:0; min-width:0; }
  /* narrow screens (the 9:16 wall panel): labels wrap onto 2 lines in a 100 px
     column ("MACHINE OPERATOR / NAME :-") so every input box gets more width */
  @media (max-width: 900px) {
    .bds-grid-3 .bds-cell-label { min-width:0; flex:0 0 100px; width:100px; white-space:normal; line-height:1.25; }
  }
  .bds-grid-time { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .bds-grid-time .bds-cell-label { min-width:0; flex:0 0 118px; width:118px; }
  @media (max-width: 900px) { .bds-grid-time .bds-cell-label { flex:0 0 92px; width:92px; white-space:normal; line-height:1.25; } }
  .bds-cell-input input { width:100%; height:100%; min-height:34px; border:none; outline:none; background:transparent; padding:6px 10px; font-size:12px; font-weight:600; color:#0f172a; font-family:inherit; box-sizing:border-box; }
  .bds-cell-input input:disabled { color:#0f172a; opacity:1; }
  .bds-cat-head { display:grid; grid-template-columns: 1fr 110px; background:#f1f5f9; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; padding:6px 10px; font-weight:800; font-size:11px; color:#0f172a; align-items:center; }
  .bds-cat-tickdown { text-align:center; font-size:9px; border-left:1px solid #cbd5e1; padding-left:8px; }
  .bds-cat-row { display:grid; grid-template-columns: 160px 1fr 110px; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; min-height:30px; }
  .bds-cat-cell-code { padding:6px 10px; font-weight:800; font-size:11px; background:#f8fafc; border-right:1px solid #cbd5e1; display:flex; align-items:center; }
  .bds-cat-cell-desc { padding:6px 10px; font-size:11px; color:#0f172a; border-right:1px solid #cbd5e1; display:flex; align-items:center; }
  .bds-cat-cell-tick { display:flex; align-items:center; justify-content:center; }
  .bds-cat-cell-tick input { width:18px; height:18px; cursor:pointer; }
  .bds-row { display:grid; grid-template-columns: 220px 1fr; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; min-height:60px; }
  .bds-row-label { padding:6px 10px; background:#f1f5f9; font-weight:800; font-size:10px; color:#0f172a; letter-spacing:.02em; border-right:1px solid #cbd5e1; display:flex; align-items:center; }
  .bds-row-input { padding:0; }
  .bds-row-input textarea { width:100%; height:100%; min-height:60px; border:none; outline:none; background:transparent; padding:6px 10px; font-size:12px; font-weight:500; color:#0f172a; font-family:inherit; resize:vertical; box-sizing:border-box; }
  .bds-divider { padding:6px 10px; background:#fee2e2; color:#991b1b; font-weight:800; font-size:11px; letter-spacing:.04em; border-left:1.5px solid #0f172a; border-right:1.5px solid #0f172a; border-top:1.5px solid #0f172a; border-bottom:1.5px solid #0f172a; }
`;

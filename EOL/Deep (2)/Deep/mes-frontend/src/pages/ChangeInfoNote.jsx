// pages/ChangeInfoNote.jsx — Change Information Note (2026-11-14; saved and
// linked 2026-11-17)
//
// The operator's CIN format (EOL/Control_Board_Docs/8_change_info_note.html,
// installed by _convert/install_sheets.py as public/control-board-docs/
// change-info-note.html: company logo + name, Save PDF, fit-to-width zoom) in
// the Control Board's sheet frame (sandboxed: no MES login or storage inside).
//
// 2026-11-17 (operator): a note is COMPULSORY on the first day an operator gets
// ● (first day) or □ (training done) on the Operator Visualization Sheet, and
// for an operator from another line / zone; Quality is alerted at once; the 4M
// sheet's MAN circle turns red with its details row filled from the note.  MES
// raises those notes itself (Phase2/routers/control_board_cin.py); this page
// lists them (pending first) and opens one in the sheet.  "New note" raises one
// by hand for any other change.  Part B (Quality feedback) is filled by Quality.
//
// 2026-11-22 (operator):
//  * a note opens in a pop-up over the list (like the Breakdown Slip), not under
//    a long list where it could not be seen; it closes with its ✕;
//  * a delete icon on every note (admin / plant_head, the server's rule).  It is
//    an HTTP DELETE, so the delete password is asked (DeleteGuard); the server
//    keeps a copy in mes_deleted_items.  A note raised by an Operator sheet mark
//    that still needs it is refused by the server (it would be raised again at
//    once), so the icon says that before any password is asked.
import TrashIcon from "../components/TrashIcon";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import PageTopbar from "../components/PageTopbar";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { usePanelFit } from "../utils/panelFit";
import { SheetDoc, CIN_SHEET, CIN_VARIANTS } from "./ControlBoard";
import OjtRecords from "../components/OjtRecords";
import DateInput from "../components/DateInput";
import ZoneSelect from "../components/ZoneSelect";   // 25-Dec-2026: one zone = picked + fixed


const STATUS_CLR = {
  A_PENDING:    { bg: "#fef2f2", fg: "#b91c1c", bd: "#fecaca" },
  QA_PENDING:   { bg: "#fffbeb", fg: "#b45309", bd: "#fde68a" },
  OPEN:         { bg: "#f0fdf4", fg: "#15803d", bd: "#bbf7d0" },
  END_PENDING:  { bg: "#eff6ff", fg: "#1d4ed8", bd: "#bfdbfe" },   // 2026-11-24: sent for closing
  CLOSED:       { bg: "#f1f5f9", fg: "#334155", bd: "#cbd5e1" },
  CANCELLED:    { bg: "#f8fafc", fg: "#94a3b8", bd: "#e2e8f0" },
  NOT_REQUIRED: { bg: "#f8fafc", fg: "#64748b", bd: "#e2e8f0" },
};
const sel = { background: "#fff", color: "#0f172a", border: "1px solid #cbd5e1", borderRadius: 8,
              padding: "7px 10px", fontSize: 14, fontFamily: "inherit", minWidth: 0 };
const lbl = { display: "block", fontSize: 11, fontWeight: 700, color: "#64748b", textTransform: "uppercase",
              letterSpacing: ".06em", marginBottom: 4 };

export default function ChangeInfoNote() {
  const { token, filterLines, user } = useAuth();
  const canDel = !!user && (user.role === "admin" || user.role === "plant_head");
  const panelFit = usePanelFit();
  const [delBusy, setDelBusy] = useState(0);
  const [params, setParams] = useSearchParams();
  const [lines, setLines] = useState([]);
  const [zoneId, setZoneId] = useState("");     // 2026-12-05 (operator): Zone filter before Line, as on the other pages
  const [lineId, setLineId] = useState("");
  const [dFrom, setDFrom] = useState("");      // 2026-12-05 (operator): Date + Shift filters too ("" = any)
  const [dTo, setDTo] = useState("");
  const [shiftF, setShiftF] = useState("");
  const [status, setStatus] = useState("open");
  const [list, setList] = useState({ items: null, error: "" });
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const picked = params.get("id") || "";
  // 2026-11-26 (operator): two types on this page — the Change Information Note and OJT
  // (On Job Training, the maintenance app's format); ?type=ojt keeps the pick
  const type = params.get("type") === "ojt" ? "ojt" : "cin";
  const setType = (tp) => {
    const p = new URLSearchParams(params);
    if (tp === "ojt") { p.set("type", "ojt"); p.delete("id"); } else p.delete("type");
    setParams(p, { replace: true });
  };

  useEffect(() => {
    let alive = true;
    api.get("/api/lines/", token)
      .then(ls => { if (alive) setLines(Array.isArray(ls) ? ls : []); })
      .catch(() => {});
    return () => { alive = false; };
  }, [token]);
  const myLines = useMemo(() => {
    const ls = typeof filterLines === "function" ? filterLines(lines) : lines;
    return ls.slice().sort((a, b) => String(a.zone_name || "").localeCompare(String(b.zone_name || ""))
                                     || String(a.line_name || "").localeCompare(String(b.line_name || "")));
  }, [lines, filterLines]);
  const mine = useMemo(() => new Set(myLines.map(l => String(l.id))), [myLines]);
  const zones = useMemo(() => {
    const m = new Map();
    for (const l of myLines) {
      if (l.zone_id != null && !m.has(String(l.zone_id))) m.set(String(l.zone_id), { id: l.zone_id, name: l.zone_name || `Zone ${l.zone_id}` });
    }
    return [...m.values()].sort((a, b) => String(a.name).localeCompare(String(b.name)));
  }, [myLines]);
  useEffect(() => {                      // a login that sees one zone opens on it
    if (zones.length === 1 && !zoneId) setZoneId(String(zones[0].id));
  }, [zones, zoneId]);
  const zoneLines = useMemo(() => myLines.filter(l => !zoneId || String(l.zone_id) === String(zoneId)), [myLines, zoneId]);
  const zoneSet = useMemo(() => new Set(zoneLines.map(l => String(l.id))), [zoneLines]);
  const pickZone = (z) => {
    setZoneId(z);
    if (lineId && !myLines.some(l => String(l.id) === String(lineId) && (!z || String(l.zone_id) === String(z)))) setLineId("");
  };

  useEffect(() => {
    let alive = true;
    // a From date older than the default window widens what the server sends (max 400 days)
    const base = status === "all" ? 120 : 45;
    const back = dFrom ? Math.ceil((Date.now() - new Date(`${dFrom}T00:00:00`).getTime()) / 86400000) + 1 : 0;
    const q = new URLSearchParams({ status, days: String(Math.min(400, Math.max(base, back || 0))) });
    if (lineId) q.set("line_id", lineId);
    api.get(`/api/control-board/cin?${q}`, token)
      .then(r => { if (alive) setList({ items: (r && r.items) || [], error: "" }); })
      .catch(e => {
        if (!alive) return;
        setList({ items: [], error: /404|Not Found/i.test(String(e && e.message))
          ? "Saved notes are available after the next MES-API restart." : "Could not load the notes." });
      });
    return () => { alive = false; };
  }, [token, lineId, status, tick, dFrom]);
  useEffect(() => {                      // other users' notes: refresh every minute
    const t = setInterval(() => setTick(x => x + 1), 60000);
    return () => clearInterval(t);
  }, []);
  // only lines this login may see (an empty scope = every line)
  const items = useMemo(() => (list.items || []).filter(x => (!mine.size || mine.has(String(x.line_id)))
                                                         && (!zoneId || zoneSet.has(String(x.line_id)))
                                                         && (!dFrom || String(x.date) >= dFrom)
                                                         && (!dTo || String(x.date) <= dTo)
                                                         && (!shiftF || String(x.shift || "").toUpperCase() === shiftF)),
                        [list.items, mine, zoneId, zoneSet, dFrom, dTo, shiftF]);
  const open = (id) => {
    const p = new URLSearchParams(params);
    if (id) p.set("id", String(id)); else p.delete("id");
    setParams(p, { replace: true });
  };
  const newNote = () => {
    if (!lineId) { setMsg("Pick a line first, then New note."); return; }
    setBusy(true); setMsg("");
    api.post("/api/control-board/cin", { line_id: Number(lineId) }, token)
      .then(r => { setTick(x => x + 1); if (r && r.id) open(r.id); })
      .catch(e => setMsg((e && e.message) || "Could not create the note."))
      .finally(() => setBusy(false));
  };
  // 2026-12-02: the server says whether (and why) a note cannot be deleted yet (del_block)
  const markLocked = (x) => !!x.del_block;
  const delNote = (x) => {
    if (markLocked(x)) {
      window.alert(`${x.no} (${x.label}, ${x.line_name}) cannot be deleted yet.\n\n${x.del_block}`);
      return;
    }
    if (!window.confirm(`Delete ${x.no} (${x.label}, ${x.line_name})?\n\n`
      + "A copy is kept in a backup and can be restored on request.")) return;
    setDelBusy(x.id);
    api.delete(`/api/cb-history/cin/${x.id}`, token)
      .then(() => { if (String(x.id) === String(picked)) open(null); setTick(t => t + 1); })
      .catch(e => {
        const m = String((e && e.message) || e);
        if (!/Delete cancelled/.test(m)) window.alert("Delete failed: " + m);
      })
      .finally(() => setDelBusy(0));
  };
  const nPend = items.filter(x => x.pending).length;

  return (
    <div style={{ padding: "18px 22px 60px", color: "#0f172a", minHeight: "100vh", background: "#f8fafc",
                  fontFamily: "'Barlow',sans-serif" }}>
      {/* 2026-11-26 (operator): the page's name is "CIN & OJT" */}
      <PageTopbar leading="CIN &" accent="OJT" />
      <div role="tablist" aria-label="Type" style={{ marginTop: 14, display: "flex", gap: 8, flexWrap: "wrap" }}>
        {[["cin", "📝", "Change Information Note (CIN)"], ["ojt", "🎓", "On Job Training (OJT)"]].map(([k, ic, tx]) => (
          <button key={k} type="button" role="tab" aria-selected={type === k} onClick={() => setType(k)}
                  style={{ display: "inline-flex", alignItems: "center", gap: 8, padding: "10px 18px", borderRadius: 10,
                           fontSize: 14.5, fontWeight: 800, cursor: "pointer", fontFamily: "inherit",
                           border: `1.5px solid ${type === k ? "#1e40af" : "#cbd5e1"}`,
                           background: type === k ? "#1e40af" : "#fff", color: type === k ? "#fff" : "#334155",
                           boxShadow: type === k ? "0 4px 12px rgba(30,64,175,.18)" : "none" }}>
            <span aria-hidden="true">{ic}</span>{tx}
          </button>
        ))}
      </div>
      {type === "ojt" && <OjtRecords token={token} canDel={canDel} />}
      {type === "cin" && (<>
      <div style={{ marginTop: 16, background: "#fff", border: "1px solid #e2e8f0", borderRadius: 14,
                    padding: "14px 16px", boxShadow: "0 1px 3px rgba(0,0,0,.05)" }}>
        <div style={{ display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" }}>
          <div style={{ flex: "1 1 160px", maxWidth: 220 }}>
            <label style={lbl}>Zone</label>
            <ZoneSelect value={zoneId} onChange={e => pickZone(e.target.value)} style={{ ...sel, width: "100%" }}>
              {zones.length !== 1 && <option value="">All zones</option>}
              {zones.map(z => <option key={z.id} value={z.id}>{z.name}</option>)}
            </ZoneSelect>
          </div>
          <div style={{ flex: "1 1 180px", maxWidth: 240 }}>
            <label style={lbl}>Line</label>
            <select value={lineId} onChange={e => setLineId(e.target.value)} style={{ ...sel, width: "100%" }}>
              <option value="">All lines</option>
              {zoneLines.map(l => <option key={l.id} value={l.id}>{l.line_name}</option>)}
            </select>
          </div>
          <div style={{ flex: "0 1 150px" }}>
            <label style={lbl}>From</label>
            <DateInput value={dFrom} onChange={e => setDFrom(e.target.value)} style={{ ...sel, width: "100%" }} />
          </div>
          <div style={{ flex: "0 1 150px" }}>
            <label style={lbl}>To</label>
            <DateInput value={dTo} onChange={e => setDTo(e.target.value)} style={{ ...sel, width: "100%" }} />
          </div>
          <div style={{ flex: "0 1 110px" }}>
            <label style={lbl}>Shift</label>
            <select value={shiftF} onChange={e => setShiftF(e.target.value)} style={{ ...sel, width: "100%" }}>
              <option value="">All</option>
              <option value="A">A</option>
              <option value="B">B</option>
            </select>
          </div>
          <div>
            <label style={lbl}>Show</label>
            <div style={{ display: "flex", border: "1px solid #cbd5e1", borderRadius: 8, overflow: "hidden" }}>
              {[["pending", "To fill"], ["open", "Open"], ["all", "All"]].map(([k, t]) => (
                <button key={k} onClick={() => setStatus(k)} style={{ border: "none", padding: "7px 12px", fontSize: 13,
                  fontWeight: 700, cursor: "pointer", fontFamily: "inherit",
                  background: status === k ? "#1e40af" : "#fff", color: status === k ? "#fff" : "#334155" }}>{t}</button>
              ))}
            </div>
          </div>
          <button onClick={newNote} disabled={busy} style={{ border: "1px solid #1e40af", background: "#1e40af", color: "#fff",
            borderRadius: 8, padding: "7px 14px", fontSize: 13, fontWeight: 700, cursor: busy ? "wait" : "pointer",
            fontFamily: "inherit", opacity: busy ? 0.6 : 1 }}>+ New note</button>
          <div style={{ flex: "1 1 220px", fontSize: 12, color: "#64748b", lineHeight: 1.45 }}>
            Raised by MES on the first day of ● / □ on the Operator Visualization Sheet, and for an operator from
            another line or zone. Part A: production · Part B: Quality.
          </div>
        </div>
        {msg && <div style={{ marginTop: 8, fontSize: 13, fontWeight: 600, color: "#b91c1c" }}>{msg}</div>}
        <div style={{ marginTop: 12, overflowX: "auto" }}>
          {list.items === null ? <div style={{ fontSize: 13, color: "#64748b", padding: 8 }}>Loading…</div>
            : list.error ? <div style={{ fontSize: 13, color: "#b91c1c", padding: 8 }}>{list.error}</div>
            : !items.length ? <div style={{ fontSize: 13, color: "#94a3b8", padding: 8 }}>No notes{status === "pending" ? " to fill" : ""}.</div>
            : (
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13, minWidth: 720 }}>
              <thead>
                <tr style={{ textAlign: "left", color: "#64748b", fontSize: 11, textTransform: "uppercase", letterSpacing: ".05em" }}>
                  {["Note", "Date (shift)", "Line", "Operator", "Why", "Status"].concat(canDel ? [""] : []).map(h => (
                    <th key={h || "del"} style={{ padding: "6px 8px", borderBottom: "1px solid #e2e8f0", fontWeight: 700 }}>{h}</th>))}
                </tr>
              </thead>
              <tbody>
                {items.map(x => {
                  const c = STATUS_CLR[x.status] || STATUS_CLR.CLOSED, on = String(x.id) === String(picked);
                  return (
                    <tr key={x.id} onClick={() => open(x.id)} style={{ cursor: "pointer", background: on ? "#eff6ff" : "transparent" }}>
                      <td style={{ padding: "7px 8px", borderBottom: "1px solid #f1f5f9", fontWeight: 700, whiteSpace: "nowrap" }}>{x.no}</td>
                      <td style={{ padding: "7px 8px", borderBottom: "1px solid #f1f5f9", whiteSpace: "nowrap" }}>{x.label}</td>
                      <td style={{ padding: "7px 8px", borderBottom: "1px solid #f1f5f9", whiteSpace: "nowrap" }}>{x.line_name}</td>
                      <td style={{ padding: "7px 8px", borderBottom: "1px solid #f1f5f9" }}>{x.who || (x.source === "MANUAL" ? "Raised by hand" : "")}</td>
                      <td style={{ padding: "7px 8px", borderBottom: "1px solid #f1f5f9", color: "#475569" }}>{x.reason_text || "—"}</td>
                      <td style={{ padding: "7px 8px", borderBottom: "1px solid #f1f5f9", whiteSpace: "nowrap" }}>
                        <span style={{ background: c.bg, color: c.fg, border: `1px solid ${c.bd}`, borderRadius: 999,
                                       padding: "2px 9px", fontSize: 12, fontWeight: 700 }}>{x.status_text}</span>
                      </td>
                      {canDel && (
                        <td style={{ padding: "4px 6px", borderBottom: "1px solid #f1f5f9", width: 40, textAlign: "center" }}>
                          <button type="button" data-delete={markLocked(x) ? undefined : ""} onClick={e => { e.stopPropagation(); delNote(x); }}
                                  disabled={delBusy === x.id} aria-label={`Delete ${x.no}`}
                                  title={markLocked(x) ? x.del_block
                                                       : `Delete ${x.no}`}
                                  style={{ display: "inline-flex", alignItems: "center", justifyContent: "center",
                                           width: 30, height: 30, padding: 0, borderRadius: 7, fontFamily: "inherit",
                                           border: `1px solid ${markLocked(x) ? "#e2e8f0" : "#fecaca"}`,
                                           background: "#fff", color: markLocked(x) ? "#cbd5e1" : "#dc2626",
                                           cursor: delBusy === x.id ? "wait" : "pointer",
                                           opacity: delBusy === x.id ? 0.5 : 1 }}>
                            <TrashIcon size={16} />
                          </button>
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
        {nPend > 0 && <div style={{ marginTop: 8, fontSize: 12, fontWeight: 700, color: "#b91c1c" }}>
          {nPend} note(s) with Part A still to fill.</div>}
      </div>
      {!picked && (
        <div style={{ marginTop: 16, background: "#fff", border: "1px dashed #cbd5e1", borderRadius: 14,
                      padding: "28px 20px", textAlign: "center", fontSize: 14, color: "#64748b" }}>
          Pick a note in the list to fill it, or <b>New note</b> for another change.
        </div>
      )}
      {/* the note in a pop-up over the page (like the Breakdown Slip); closes only
          with its ✕, so a stray tap outside never closes it */}
      {picked && (
        <div role="dialog" aria-label="Change Information Note"
             style={{ position: "fixed", inset: 0, zIndex: 10500, background: "rgba(15,23,42,.55)",
                      backdropFilter: "blur(2px)", overflowY: "auto",
                      padding: "calc(var(--cap-sat, 0px) * var(--mes-zinv, 1) + 16px) 12px 16px" }}>
          <div style={{ maxWidth: 1180, margin: "0 auto" }}>
            <SheetDoc key={picked} sheet={CIN_SHEET} n={0} variants={CIN_VARIANTS} token={token} cinId={Number(picked)}
                      panelFit={panelFit}
                      onClose={() => open(null)} onCinSaved={() => setTick(x => x + 1)} />
          </div>
        </div>
      )}
      </>)}
    </div>
  );
}

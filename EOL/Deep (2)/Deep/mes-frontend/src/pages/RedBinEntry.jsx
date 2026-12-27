// 2026-12-16 — Red Bin Entry: the Red Bin portal's Rejection Entry form inside MES (operator: "red bin app per
// mes login bna de … inside page name red bin entry"). The form itself is the portal's own, ported unchanged
// (src/redbin-entry/, port.py in /home/server/mes_test_site/rbentry_1216); every save goes to the portal's API
// through MES-API (routers/redbin_entry.py), so the Red Bin number, containment, QPR and audit stay the portal's.
// The person entering gives name + employee code once on this device (like the portal's production.team sign-in).
import { useCallback, useEffect, useMemo, useState } from "react";
import { useAuth } from "../context/AuthContext";
import PageTopbar from "../components/PageTopbar";
import RejectionEntryForm from "../redbin-entry/rejection-entry-form";
import { RbCtx, setRbAuth } from "../redbin-entry/rbShim";
import "../redbin-entry/redbin-entry.css";

const CODE_RE = /^[A-Za-z0-9./-]{1,20}$/;
const cleanName = (s) => String(s || "").replace(/\s+/g, " ").trim();
const cleanCode = (s) => String(s || "").replace(/\s+/g, "").trim();

function EntererBar({ emp, onSave, defaults, username }) {
  const [edit, setEdit] = useState(!emp);
  const [name, setName] = useState(emp?.name || "");
  const [code, setCode] = useState(emp?.code || defaults?.employeeCode || "");
  const [err, setErr] = useState("");
  useEffect(() => { if (!emp) setEdit(true); }, [emp]);
  const save = (e) => {
    e?.preventDefault();
    const n = cleanName(name), c = cleanCode(code);
    if (n.length < 2 || n.length > 60) return setErr("Enter your name (2–60 letters).");
    if (!CODE_RE.test(c)) return setErr("Enter your employee code (letters, digits, . / -; up to 20).");
    setErr(""); setEdit(false); onSave({ name: n, code: c });
  };
  if (!edit && emp) {
    return (
      <div className="rbe-who">
        Entering as <b>{emp.name}</b> ({emp.code}) <span className="rbe-sub">· MES login {username}</span>
        <button type="button" className="rbe-link" onClick={() => setEdit(true)}>Change</button>
      </div>
    );
  }
  return (
    <form className="rbe-who rbe-who-edit" onSubmit={save}>
      <span>Who is entering? Your name and employee code go on every Red Bin record you save.</span>
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Your name" maxLength={60} autoFocus />
      <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="Employee code" maxLength={20} style={{ width: 140 }} />
      <button type="submit" className="rbe-btn">Start</button>
      {emp && <button type="button" className="rbe-link" onClick={() => { setEdit(false); setErr(""); setName(emp.name); setCode(emp.code); }}>Cancel</button>}
      {err && <b className="rbe-err">{err}</b>}
    </form>
  );
}

export default function RedBinEntry() {
  const { token, user } = useAuth();
  const [m, setM] = useState(null);
  const [err, setErr] = useState("");
  const [epoch, setEpoch] = useState(0);
  const key = `rb_entry_emp_${user?.username || ""}`;
  const [emp, setEmp] = useState(null);
  useEffect(() => {
    try { setEmp(JSON.parse(localStorage.getItem(key) || "null")); } catch { setEmp(null); }
  }, [key]);

  const load = useCallback(async (fresh) => {
    if (!token) return;
    try {
      const r = await fetch(`/api/redbin-entry/masters${fresh ? "?fresh=1" : ""}`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { setErr(d.error || d.detail || `Could not load the Red Bin lists (${r.status}).`); return; }
      setErr(""); setM(d);
    } catch { setErr("Could not reach MES — check the network and reload."); }
  }, [token]);
  useEffect(() => { load(false); }, [load]);

  const zone = m?.defaults?.zoneId || "";
  useEffect(() => { setRbAuth({ token, name: emp?.name || "", code: emp?.code || "", zone: zone || "ALL" }); }, [token, emp, zone]);

  const session = useMemo(() => ({
    name: emp?.name || "", zoneId: zone || null, role: "PRODUCTION_ZONE", username: "mes",
  }), [emp, zone]);
  const ctx = useMemo(() => ({ refresh: () => load(true) }), [load]);

  const saveEmp = (e) => {
    try { localStorage.setItem(key, JSON.stringify(e)); } catch {}
    setEmp(e); setEpoch((n) => n + 1);
  };

  return (
    <div className="rbe-page">
      <style>{`
        .rbe-page { display: flex; flex-direction: column; min-height: 100%; background: #f1f5f9; }
        .rbe-who { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 6px 10px 0; padding: 6px 12px;
          background: #fff; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 14px; color: #1e293b; }
        .rbe-who-edit { border-color: #f59e0b; background: #fffbeb; }
        .rbe-who input { border: 1px solid #94a3b8; border-radius: 6px; padding: 5px 8px; font-size: 14px; min-width: 0; }
        .rbe-sub { color: #64748b; font-size: 12.5px; }
        .rbe-btn { background: #dc2626; color: #fff; border: 0; border-radius: 6px; padding: 6px 16px; font-weight: 700; cursor: pointer; }
        .rbe-link { background: none; border: 0; color: #1d4ed8; font-weight: 700; cursor: pointer; padding: 2px 6px; }
        .rbe-err { color: #b91c1c; font-size: 13px; }
        .rbe-note { margin: 6px 10px 0; padding: 8px 12px; border-radius: 8px; font-size: 13.5px; }
        .rbe-note.warn { background: #fef3c7; border: 1px solid #f59e0b; color: #78350f; }
        .rbe-note.bad { background: #fee2e2; border: 1px solid #ef4444; color: #7f1d1d; }
        .rbe-note code { background: #fff; padding: 1px 4px; border-radius: 4px; font-size: 12.5px; }
        .rbe-form { flex: 1; min-height: 560px; height: calc(100dvh - 150px); margin: 6px 10px 10px; padding: 8px;
          background: #f8fafc; border-radius: 10px; }
        /* phones: the form's Date box sits top-left over the centred title — move the title below it */
        @media (max-width: 640px) { .rbe-form div.relative.text-center:has(#entry-date) { padding-top: 38px; } }
      `}</style>
      <PageTopbar leading="Red Bin" accent="Entry" />
      {err && <div className="rbe-note bad">{err} <button type="button" className="rbe-link" onClick={() => load(true)}>Try again</button></div>}
      {m && !m.configured && (
        <div className="rbe-note warn">
          The Red Bin login for MES is not set yet, so entries cannot be saved.{" "}
          {m.isAdmin ? <>Admin: create the Red Bin user (Masters → Users, role Production Line Leader), then on the server run{" "}
            <code>.venv-linux/bin/python set_redbin_entry_login.py</code> in Phase2 and type its password.</> : "Ask the MES admin."}
        </div>
      )}
      {m && m.level === "read" && <div className="rbe-note warn">View only for this login — entries cannot be saved.</div>}
      {m && !m.zones?.length && (
        <div className="rbe-note bad">No Red Bin zone is given to this login. Ask the MES admin: Admin → Users → Access → Red Bin Entry → Show the zone.</div>
      )}
      {m && m.zones?.length > 0 && <EntererBar emp={emp} onSave={saveEmp} defaults={m.defaults} username={user?.username} />}
      {m && emp && m.zones?.length > 0 && (
        <div className="rbe-form rbx">
          <RbCtx.Provider value={ctx}>
            <RejectionEntryForm
              key={`${emp.code}:${epoch}`}
              session={session}
              zones={m.zones}
              lines={m.lines}
              machines={m.machines}
              models={m.models}
              parts={m.parts}
              shifts={m.shifts}
              defects={m.defects}
              reasons={m.reasons}
              lineModelMap={m.lineModelMap}
              zoneModelMap={m.zoneModelMap}
            />
          </RbCtx.Provider>
        </div>
      )}
      {!m && !err && <div className="rbe-note">Loading the Red Bin lists…</div>}
    </div>
  );
}

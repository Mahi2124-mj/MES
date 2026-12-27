// IdleRedirectPage.jsx — Admin → Admin → Idle Page Redirect.  29-Nov-2026.
//
// One plant-wide rule: a screen nobody touches for the set minutes goes back
// to the chosen page.  Saved through /api/idle-redirect
// (Phase2/routers/idle_redirect.py); every screen applies it with
// components/IdleRedirect.jsx (within 5 minutes of a save, this screen at once).
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { getApkInfo } from "../api/appVersion";
import { idlePages, pageLabel, normPath } from "../components/IdleRedirect";

const DEFAULTS = {
  enabled: false, target: "/dashboard", panel_home: true, idle_minutes: 10, warn_seconds: 15,
  apply_on: "lan", skip_walls: true, skip_typing: true, skip_video: true,
  exclude_paths: [], exempt_users: [],
};

const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18, marginBottom: 16 };
const h = { fontSize: 13, fontWeight: 800, color: "#0f172a", marginBottom: 4 };
const sub = { fontSize: 12, color: "#64748b", marginBottom: 12, lineHeight: 1.5 };
const lab = { fontSize: 11, fontWeight: 700, color: "#475569", textTransform: "uppercase", letterSpacing: ".05em",
              marginBottom: 6 };
const inp = { padding: "7px 9px", border: "1px solid #cbd5e1", borderRadius: 7, fontSize: 13, background: "#fff",
              color: "#0f172a", fontFamily: "inherit" };
const th = { textAlign: "left", padding: "6px 10px", fontSize: 11, color: "#475569", background: "#f8fafc",
             borderBottom: "1px solid #e2e8f0" };
const td = { padding: "6px 10px", fontSize: 12, borderBottom: "1px solid #f1f5f9", color: "#0f172a" };

const PATH_RE = /^\/[A-Za-z0-9_\-./?=&%:#+~]*$/;
const okPath = (p) => !!p && p.length <= 200 && !p.startsWith("//") && PATH_RE.test(p);
const when = (s) => {
  if (!s) return "—";
  const d = new Date(String(s).replace(" ", "T"));
  return isNaN(d) ? String(s) : d.toLocaleString("en-GB", { day: "2-digit", month: "short", year: "numeric",
                                                           hour: "2-digit", minute: "2-digit" });
};
const clean = (f) => ({
  ...DEFAULTS, ...f,
  idle_minutes: Number(f.idle_minutes) || 0,
  warn_seconds: Number(f.warn_seconds) || 0,
  exclude_paths: [...(f.exclude_paths || [])],
  exempt_users: [...(f.exempt_users || [])],
});

function Toggle({ on, onChange, disabled }) {
  return (
    <button type="button" role="switch" aria-checked={!!on} disabled={disabled}
            onClick={() => onChange(!on)}
            style={{ width: 54, height: 30, borderRadius: 999, border: "none", padding: 3, flexShrink: 0,
                     background: on ? "#16a34a" : "#cbd5e1", cursor: disabled ? "default" : "pointer",
                     transition: "background .15s", display: "flex", justifyContent: on ? "flex-end" : "flex-start" }}>
      <span style={{ width: 24, height: 24, borderRadius: "50%", background: "#fff",
                     boxShadow: "0 1px 3px rgba(0,0,0,.25)" }} />
    </button>
  );
}

function Check({ checked, onChange, disabled, children, note }) {
  return (
    <label style={{ display: "flex", alignItems: "flex-start", gap: 9, fontSize: 13, color: "#0f172a",
                    cursor: disabled ? "default" : "pointer", opacity: disabled ? 0.55 : 1 }}>
      <input type="checkbox" checked={!!checked} disabled={disabled} style={{ marginTop: 2 }}
             onChange={e => onChange(e.target.checked)} />
      <span>{children}{note && <span style={{ display: "block", fontSize: 12, color: "#64748b" }}>{note}</span>}</span>
    </label>
  );
}

function Chips({ items, render, onRemove, disabled, empty }) {
  if (!items.length) return <div style={{ fontSize: 12, color: "#94a3b8" }}>{empty}</div>;
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
      {items.map(x => (
        <span key={x} style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "4px 6px 4px 10px",
                               borderRadius: 999, background: "#eff6ff", border: "1px solid #bfdbfe",
                               fontSize: 12, color: "#1e3a8a" }}>
          {render(x)}
          {!disabled && (
            <button type="button" onClick={() => onRemove(x)} title="Remove from the list" aria-label="Remove"
                    style={{ border: "none", background: "transparent", color: "#1e40af", cursor: "pointer",
                             fontSize: 15, lineHeight: 1, padding: "0 4px" }}>×</button>
          )}
        </span>
      ))}
    </div>
  );
}

const SEG = (on) => ({ padding: "7px 14px", fontSize: 13, fontWeight: 700, cursor: "pointer",
                       border: "1px solid " + (on ? "#1e40af" : "#cbd5e1"), background: on ? "#1e40af" : "#fff",
                       color: on ? "#fff" : "#334155", fontFamily: "inherit" });

export default function IdleRedirectPage({ toast, readOnly = false }) {
  const { token } = useAuth();
  const [d, setD] = useState(null);
  const [form, setForm] = useState(null);
  const [err, setErr] = useState("");
  const [saving, setSaving] = useState(false);
  const [users, setUsers] = useState([]);
  const [custom, setCustom] = useState(false);
  const [addPath, setAddPath] = useState("");
  const say = useCallback((m, t = "ok") => (toast ? toast(m, t) : alert(m)), [toast]);

  const pages = useMemo(() => idlePages(), []);
  const sections = useMemo(() => {
    const out = [];
    for (const p of pages) {
      let g = out.find(x => x.section === p.section);
      if (!g) out.push(g = { section: p.section, items: [] });
      g.items.push(p);
    }
    return out;
  }, [pages]);
  const isMenuPage = (p) => normPath(p) === "/" || pages.some(x => normPath(x.path) === normPath(p));

  const load = useCallback(async () => {
    try {
      const r = await api.get("/api/idle-redirect?log=1", token);
      setD(r); setErr("");
      const s = { ...DEFAULTS, ...(r.settings || {}) };
      setForm(s);
      setCustom(!isMenuPage(s.target));
    } catch (e) {
      setErr(/404|Not Found/i.test(String(e && e.message)) ? "This page becomes active after the next MES-API restart."
                                                         : "Could not load the idle redirect settings.");
    }
  }, [token]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);   // eslint-disable-line react-hooks/set-state-in-effect
  useEffect(() => {
    api.get("/api/users/", token)
      .then(u => setUsers((Array.isArray(u) ? u : []).map(x => String(x.username || "")).filter(Boolean)
                            .sort((a, b) => a.localeCompare(b))))
      .catch(() => setUsers([]));
  }, [token]);

  if (err) return <div style={{ ...card, color: "#b45309" }}>{err}</div>;
  if (!d || !form) return <div style={card}>Loading…</div>;

  const saved = { ...DEFAULTS, ...(d.settings || {}) };
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const f = form;
  const targetOk = okPath(String(f.target || "").trim());
  const minsOk = Number(f.idle_minutes) >= 1 && Number(f.idle_minutes) <= 240;
  const warnOk = Number(f.warn_seconds) >= 0 && Number(f.warn_seconds) <= 120;
  const valid = targetOk && minsOk && warnOk;
  const dirty = JSON.stringify(clean(f)) !== JSON.stringify(clean(saved));

  let lan = false; try { lan = getApkInfo().isLan; } catch { /* ignore */ }
  const applies = saved.enabled && (saved.apply_on === "both" || (saved.apply_on === "web" ? !lan : lan));

  const save = async () => {
    if (!valid) return;
    setSaving(true);
    try {
      const body = { ...clean(f), target: String(f.target).trim() };
      const r = await api.put("/api/idle-redirect", body, token);
      setD(r);
      const s = { ...DEFAULTS, ...(r.settings || {}) };
      setForm(s);
      setCustom(!isMenuPage(s.target));
      try { window.dispatchEvent(new CustomEvent("mes-idle-cfg", { detail: { settings: s } })); } catch { /* ignore */ }
      say(s.enabled ? "Saved — idle redirect is ON" : "Saved — idle redirect is OFF");
    } catch (e) {
      say((e && e.message) || "Save failed", "err");
    }
    setSaving(false);
  };

  const preview = () => {
    try {
      window.dispatchEvent(new CustomEvent("mes-idle-preview", {
        detail: { label: pageLabel(f.target), target: f.target, seconds: Number(f.warn_seconds) || 10 },
      }));
    } catch { /* ignore */ }
  };

  const addExclude = (p) => {
    const v = normPath(String(p || "").trim());
    if (!okPath(v)) { say("Type a page address that starts with /", "err"); return; }
    if (f.exclude_paths.some(x => normPath(x) === v)) return;
    set("exclude_paths", [...f.exclude_paths, v]);
    setAddPath("");
  };
  const addUser = (u) => {
    if (!u || f.exempt_users.some(x => x.toLowerCase() === u.toLowerCase())) return;
    set("exempt_users", [...f.exempt_users, u]);
  };

  const pickTarget = (v) => {
    if (v === "__custom") { setCustom(true); set("target", isMenuPage(f.target) ? "" : f.target); return; }
    setCustom(false);
    set("target", v);
  };

  const dis = readOnly;
  const freeUsers = users.filter(u => !f.exempt_users.some(x => x.toLowerCase() === u.toLowerCase()));
  const freePages = pages.filter(p => !f.exclude_paths.some(x => normPath(x) === normPath(p.path)));

  return (
    <div style={{ maxWidth: 1080 }}>
      <div style={card}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <div style={h}>Idle Page Redirect</div>
          <span style={{ fontSize: 11, fontWeight: 800, padding: "2px 10px", borderRadius: 999,
                         background: saved.enabled ? "#dcfce7" : "#f1f5f9", color: saved.enabled ? "#166534" : "#475569" }}>
            {saved.enabled ? "ON" : "OFF"}
          </span>
        </div>
        <div style={sub}>
          A screen nobody touches for the set time goes back to the chosen page. A notice counts down first;
          any touch on the screen cancels it.
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 14px", borderRadius: 10,
                      background: f.enabled ? "#f0fdf4" : "#f8fafc", border: `1px solid ${f.enabled ? "#bbf7d0" : "#e2e8f0"}`,
                      marginBottom: 16 }}>
          <Toggle on={f.enabled} disabled={dis} onChange={v => set("enabled", v)} />
          <div>
            <div style={{ fontSize: 14, fontWeight: 800, color: "#0f172a" }}>
              Redirect idle screens {f.enabled ? "ON" : "OFF"}
            </div>
            <div style={{ fontSize: 12, color: "#64748b" }}>
              {f.enabled ? `After ${Number(f.idle_minutes) || "—"} min without a touch → ${pageLabel(f.target)}`
                         : "Screens stay on their page."}
            </div>
          </div>
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(300px,1fr))", gap: 18 }}>
          <div>
            <div style={lab}>Go to</div>
            <select style={{ ...inp, width: "100%" }} disabled={dis}
                    value={custom ? "__custom" : (normPath(f.target) === "/" ? "/" : f.target)}
                    onChange={e => pickTarget(e.target.value)}>
              <option value="/">Home page (each login's first page)</option>
              {sections.map(g => (
                <optgroup key={g.section} label={g.section}>
                  {g.items.map(p => <option key={p.key} value={p.path}>{p.label}</option>)}
                </optgroup>
              ))}
              <option value="__custom">Other page (type the address)…</option>
            </select>
            {custom && (
              <div style={{ marginTop: 8 }}>
                <input style={{ ...inp, width: "100%", boxSizing: "border-box",
                                borderColor: targetOk ? "#cbd5e1" : "#dc2626" }}
                       disabled={dis} value={f.target} placeholder="e.g. /YHB_SS/MANAGEMENT"
                       onChange={e => set("target", e.target.value)} />
                <div style={{ fontSize: 12, color: targetOk ? "#64748b" : "#dc2626", marginTop: 4 }}>
                  {targetOk ? `Opens ${pageLabel(f.target)}` : "Type the page address after the site name, starting with /"}
                </div>
              </div>
            )}
            <div style={{ fontSize: 12, color: "#64748b", marginTop: 6 }}>
              A login without access to this page goes to its own home page instead.
            </div>
          </div>

          <div>
            <div style={lab}>Applies to</div>
            <div style={{ display: "flex" }}>
              {[["lan", "LAN panels"], ["web", "Website"], ["both", "Both"]].map(([k, t], i, a) => (
                <button key={k} type="button" disabled={dis} onClick={() => set("apply_on", k)}
                        style={{ ...SEG(f.apply_on === k),
                                 borderRadius: i === 0 ? "8px 0 0 8px" : i === a.length - 1 ? "0 8px 8px 0" : 0,
                                 marginLeft: i ? -1 : 0 }}>{t}</button>
              ))}
            </div>
            <div style={{ marginTop: 10 }}>
              <Check checked={f.panel_home} disabled={dis || f.apply_on === "web"}
                     onChange={v => set("panel_home", v)}
                     note="Set in Production Panel → Panel Displays. Other screens use the page above.">
                A LAN panel with a Panel Displays mapping opens its own dashboard
              </Check>
            </div>
          </div>

          <div>
            <div style={lab}>After no touch for</div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <input type="number" min={1} max={240} disabled={dis}
                     style={{ ...inp, width: 80, borderColor: minsOk ? "#cbd5e1" : "#dc2626" }}
                     value={f.idle_minutes} onChange={e => set("idle_minutes", e.target.value)} />
              <span style={{ fontSize: 13 }}>minutes</span>
              {[5, 10, 15, 30, 60].map(m => (
                <button key={m} type="button" disabled={dis} onClick={() => set("idle_minutes", m)}
                        style={{ ...SEG(Number(f.idle_minutes) === m), padding: "4px 10px", fontSize: 12, borderRadius: 999 }}>
                  {m}
                </button>
              ))}
            </div>
            {!minsOk && <div style={{ fontSize: 12, color: "#dc2626", marginTop: 4 }}>1 to 240 minutes</div>}
          </div>

          <div>
            <div style={lab}>Notice before the page changes</div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <input type="number" min={0} max={120} disabled={dis}
                     style={{ ...inp, width: 80, borderColor: warnOk ? "#cbd5e1" : "#dc2626" }}
                     value={f.warn_seconds} onChange={e => set("warn_seconds", e.target.value)} />
              <span style={{ fontSize: 13 }}>seconds</span>
              <span style={{ fontSize: 12, color: "#64748b" }}>(0 = change without a notice)</span>
            </div>
            {!warnOk && <div style={{ fontSize: 12, color: "#dc2626", marginTop: 4 }}>0 to 120 seconds</div>}
          </div>
        </div>
      </div>

      <div style={card}>
        <div style={h}>Never redirect</div>
        <div style={sub}>The screen keeps its page in these cases.</div>
        <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 18 }}>
          <Check checked={f.skip_walls} disabled={dis} onChange={v => set("skip_walls", v)}>
            From the TV wall dashboards (Management, Supervisor, Fullscreen)
          </Check>
          <Check checked={f.skip_typing} disabled={dis} onChange={v => set("skip_typing", v)}
                 note="Nothing typed is lost; the timer starts again once the box is left.">
            While a box with typed text has the cursor
          </Check>
          <Check checked={f.skip_video} disabled={dis} onChange={v => set("skip_video", v)}>
            While a video is playing
          </Check>
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(300px,1fr))", gap: 18 }}>
          <div>
            <div style={lab}>These pages</div>
            <Chips items={f.exclude_paths} render={pageLabel} disabled={dis} empty="No pages added."
                   onRemove={x => set("exclude_paths", f.exclude_paths.filter(y => y !== x))} />
            {!dis && (
              <div style={{ display: "flex", gap: 8, marginTop: 10, flexWrap: "wrap" }}>
                <select style={{ ...inp, flex: "1 1 180px" }} value=""
                        onChange={e => { if (e.target.value) addExclude(e.target.value); }}>
                  <option value="">Add a page…</option>
                  {sections.map(g => (
                    <optgroup key={g.section} label={g.section}>
                      {freePages.filter(p => p.section === g.section)
                                .map(p => <option key={p.key} value={p.path}>{p.label}</option>)}
                    </optgroup>
                  ))}
                </select>
                <input style={{ ...inp, flex: "1 1 160px" }} value={addPath} placeholder="or type an address, e.g. /cms-portal"
                       onChange={e => setAddPath(e.target.value)}
                       onKeyDown={e => { if (e.key === "Enter") addExclude(addPath); }} />
                <button type="button" onClick={() => addExclude(addPath)} disabled={!addPath.trim()}
                        style={{ ...SEG(false), borderRadius: 8 }}>Add</button>
              </div>
            )}
            <div style={{ fontSize: 12, color: "#64748b", marginTop: 6 }}>
              An address also covers the pages under it.
            </div>
          </div>

          <div>
            <div style={lab}>These logins</div>
            <Chips items={f.exempt_users} render={x => x} disabled={dis} empty="No logins added."
                   onRemove={x => set("exempt_users", f.exempt_users.filter(y => y !== x))} />
            {!dis && (
              <select style={{ ...inp, width: "100%", marginTop: 10 }} value=""
                      onChange={e => { if (e.target.value) addUser(e.target.value); }}>
                <option value="">Add a login…</option>
                {freeUsers.map(u => <option key={u} value={u}>{u}</option>)}
              </select>
            )}
          </div>
        </div>
      </div>

      {!readOnly && (
        <div style={{ ...card, display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <button type="button" onClick={save} disabled={saving || !dirty || !valid}
                  style={{ background: dirty && valid ? "#1e40af" : "#94a3b8", color: "#fff", border: "none",
                           borderRadius: 8, padding: "9px 22px", fontWeight: 700, fontSize: 13,
                           cursor: dirty && valid ? "pointer" : "default" }}>
            {saving ? "Saving…" : "Save"}
          </button>
          <button type="button" onClick={preview}
                  style={{ ...SEG(false), borderRadius: 8 }}>Preview the notice</button>
          {dirty && (
            <button type="button" onClick={() => { setForm({ ...saved }); setCustom(!isMenuPage(saved.target)); }}
                    style={{ ...SEG(false), borderRadius: 8 }}>Undo changes</button>
          )}
          <span style={{ fontSize: 12, color: "#64748b" }}>
            {d.saved ? `Last saved by ${d.updated_by || "—"} · ${when(d.updated_at)}.` : "Not saved yet (OFF)."}
            {" "}Screens pick up a change within 5 minutes.
          </span>
          <span style={{ fontSize: 12, color: "#94a3b8", width: "100%" }}>
            This screen is {lan ? "a LAN panel" : "on the website"}: the saved rule {applies ? "applies" : "does not apply"} here.
          </span>
        </div>
      )}

      <div style={card}>
        <div style={h}>Recent changes</div>
        {!(d.log && d.log.length) ? (
          <div style={{ fontSize: 12, color: "#94a3b8" }}>Nothing yet.</div>
        ) : (
          <div style={{ maxHeight: 320, overflow: "auto", border: "1px solid #e2e8f0", borderRadius: 8 }}>
            <table style={{ width: "100%", borderCollapse: "collapse" }}>
              <thead><tr><th style={th}>When</th><th style={th}>Change</th><th style={th}>By</th></tr></thead>
              <tbody>
                {d.log.map((r, i) => (
                  <tr key={i}>
                    <td style={{ ...td, whiteSpace: "nowrap" }}>{when(r.ts)}</td>
                    <td style={td}>{r.note}</td>
                    <td style={td}>{r.by_user || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

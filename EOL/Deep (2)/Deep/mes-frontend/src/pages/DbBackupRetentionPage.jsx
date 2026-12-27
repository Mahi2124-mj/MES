// DbBackupRetentionPage.jsx — Admin → Admin → DB Backup Retention.  2026-11-19.
//
// The 30-min backup job (Deep/sync_local_to_210.sh) writes a full database
// dump every run (~1.9 GB, ~92 GB a day) and never deleted old ones.  Here the
// admin sets how many days to keep, counted back from the latest backup's day,
// optionally thinning older days to one backup per day.  Auto-delete is OFF
// until switched on; the preview always shows what WOULD be deleted.
// API: /api/db-dump-retention (routers/db_dump_retention.py).  The delete runs
// in the backup job (Phase2/dump_retention.py).
// 4-Dec-2026 (operator): the delete limit per run (was a fixed 400) and WHEN the
// delete runs (after every backup, or once a day at a set time) are settings, and
// every save needs the Delete password (Settings → Delete password).
import { useCallback, useEffect, useRef, useState } from "react";
import { api, setPathHeader } from "../api/client";
import { useAuth } from "../context/AuthContext";

const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18, marginBottom: 16 };
const h = { fontSize: 13, fontWeight: 800, color: "#0f172a", marginBottom: 4 };
const sub = { fontSize: 12, color: "#64748b", marginBottom: 12 };
const inp = { width: 74, padding: "5px 7px", border: "1px solid #cbd5e1", borderRadius: 6, fontSize: 13 };
const th = { textAlign: "left", padding: "6px 10px", fontSize: 11, color: "#475569", background: "#f8fafc",
             borderBottom: "1px solid #e2e8f0", position: "sticky", top: 0 };
const td = { padding: "5px 10px", fontSize: 12, borderBottom: "1px solid #f1f5f9", color: "#0f172a" };

const num = (n) => (n == null ? "—" : Number(n).toLocaleString("en-IN"));
const gb = (n) => (n == null ? "—" : n >= 1000 ? `${(n / 1000).toFixed(2)} TB` : `${Number(n).toFixed(1)} GB`);
const when = (s) => {
  if (!s) return "—";
  const d = new Date(String(s).replace(" ", "T"));
  return isNaN(d) ? String(s) : d.toLocaleString("en-GB", { day: "2-digit", month: "short", year: "numeric",
                                                           hour: "2-digit", minute: "2-digit" });
};
const day = (s) => {
  if (!s) return "—";
  const d = new Date(String(s).slice(0, 10) + "T00:00:00");
  return isNaN(d) ? String(s) : d.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" });
};
// The footage disk guard (CMS) keeps this much free by deleting camera video.
const FOOTAGE_GUARD_GB = 2000;
const API = "/api/db-dump-retention";
// The backup job runs at :00 and :30, so a daily time is picked in 30-min steps.
const TIMES = Array.from({ length: 48 }, (_, i) =>
  `${String(Math.floor(i / 2)).padStart(2, "0")}:${i % 2 ? "30" : "00"}`);

function Tile({ label, value, note, tone = "#1e40af" }) {
  return (
    <div style={{ border: "1px solid #e2e8f0", borderTop: `3px solid ${tone}`, borderRadius: 8, padding: "8px 10px" }}>
      <div style={{ fontSize: 11, color: "#64748b" }}>{label}</div>
      <div style={{ fontSize: 19, fontWeight: 800, color: "#0f172a" }}>{value}</div>
      {note && <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>{note}</div>}
    </div>
  );
}

export default function DbBackupRetentionPage({ toast, readOnly = false }) {
  const { token } = useAuth();
  const [d, setD] = useState(null);
  const [form, setForm] = useState(null);
  const [err, setErr] = useState("");
  const [saving, setSaving] = useState(false);
  const [pw, setPw] = useState("");
  const [pwErr, setPwErr] = useState("");
  const say = useCallback((m, t = "ok") => (toast ? toast(m, t) : alert(m)), [toast]);
  const seq = useRef(0);

  const load = useCallback(async (q) => {
    const n = ++seq.current;
    try {
      const qs = q ? `?keep_days=${q.keep_days}&daily_after_days=${q.daily_after_days}` : "";
      const r = await api.get(`${API}${qs}`, token);
      if (n !== seq.current) return;
      setD(r); setErr("");
      if (!q) setForm({ ...r.settings });
    } catch (e) {
      if (n !== seq.current) return;
      setErr(/404|Not Found/i.test(String(e && e.message)) ? "This page becomes active after the next MES-API restart."
                                                         : "Could not load the backup retention settings.");
    }
  }, [token]);
  useEffect(() => { load(); }, [load]);   // eslint-disable-line react-hooks/set-state-in-effect

  // Live preview while the numbers are edited (not saved).
  useEffect(() => {
    if (!form || !d) return undefined;
    const f = d.preview_for || {};
    if (f.keep_days === Number(form.keep_days) && f.daily_after_days === Number(form.daily_after_days)) return undefined;
    const t = setTimeout(() => load({ keep_days: Number(form.keep_days) || 0,
                                      daily_after_days: Number(form.daily_after_days) || 0 }), 400);
    return () => clearTimeout(t);
  }, [form?.keep_days, form?.daily_after_days]);   // eslint-disable-line react-hooks/exhaustive-deps

  if (err) return <div style={{ ...card, color: "#b45309" }}>{err}</div>;
  if (!d || !form) return <div style={card}>Loading…</div>;

  const p = d.preview;
  const s = d.settings;
  const lim = d.limits || {};
  const disk = p.disk || {};
  const growth = Math.max(0, (p.projected_gb || 0) - (p.keep_gb || 0));
  const headroom = (disk.free_gb || 0) + (p.delete_gb || 0) - FOOTAGE_GUARD_GB;
  const eatsFootage = growth > Math.max(0, headroom);
  const perRun = Math.min(lim.max_per_run_cap || 5000, Math.max(lim.min_per_run || 1, Number(form.max_per_run) || 0));
  const daily = form.run_mode === "daily";
  const whenTxt = daily ? `once a day at ${form.run_at}` : "after every backup (every 30 min)";
  const dirty = form.enabled !== s.enabled || Number(form.keep_days) !== s.keep_days
             || Number(form.daily_after_days) !== s.daily_after_days
             || Number(form.max_per_run) !== s.max_per_run
             || form.run_mode !== s.run_mode || form.run_at !== s.run_at;
  const runs = p.delete_files ? Math.ceil(p.delete_files / perRun) : 0;
  const runsTxt = daily ? `about ${runs} day(s), one run a day at ${form.run_at}`
                        : `about ${runs} run(s), 30 min apart`;
  const pwSet = d.password_set !== false;
  const canSave = dirty && !!pw && pwSet && !saving;

  const save = async () => {
    if (!pw) { setPwErr("Enter the Delete password to save."); return; }
    const body = { enabled: !!form.enabled, keep_days: Number(form.keep_days) || 0,
                   daily_after_days: Number(form.daily_after_days) || 0,
                   max_per_run: perRun, run_mode: daily ? "daily" : "every", run_at: form.run_at };
    if (body.enabled && p.delete_files > 0) {
      const ok = window.confirm(
        `Auto-delete will be ON.\n\nThe backup job will permanently delete ` +
        `${num(p.delete_files)} old backup file(s), ${gb(p.delete_gb)}, at most ${num(perRun)} per run, ` +
        `${whenTxt} (${runsTxt}).\n\nDeleted backups cannot be recovered. Continue?`);
      if (!ok) return;
    }
    setSaving(true); setPwErr("");
    setPathHeader(API, "X-Delete-Password", encodeURIComponent(pw));
    try {
      const r = await api.put(API, body, token);
      setD(r); setForm({ ...r.settings });
      say(body.enabled ? "Saved — auto-delete is ON" : "Saved — auto-delete is OFF");
    } catch (e) {
      const m = (e && e.message) || "Save failed";
      if (/password/i.test(m)) setPwErr(m);
      say(m, "err");
    } finally {
      setPathHeader(API);
      setPw("");
    }
    setSaving(false);
  };

  return (
    <div style={{ maxWidth: 1080 }}>
      <div style={card}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <div style={h}>DB Backup Retention</div>
          <span style={{ fontSize: 11, fontWeight: 800, padding: "2px 10px", borderRadius: 999,
                         background: s.enabled ? "#dcfce7" : "#f1f5f9", color: s.enabled ? "#166534" : "#475569" }}>
            AUTO-DELETE {s.enabled ? "ON" : "OFF"}
          </span>
        </div>
        <div style={sub}>
          A full database backup is taken every 30 minutes and kept on the video disk. Set how many days of
          backups to keep, counted back from the latest backup's day. Older backups are deleted only while
          auto-delete is ON. The newest {lim.min_keep || 5} backups are always kept.
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(170px,1fr))", gap: 10 }}>
          <Tile label="Backups on disk" value={num(p.total_files)} note={gb(p.total_gb)} />
          <Tile label="Latest backup" value={day(p.newest)} note={when(p.newest)} tone="#15803d" />
          <Tile label="Oldest backup" value={day(p.oldest)} note={`${num(p.days.length)} days on disk`} tone="#64748b" />
          <Tile label="Per day now" value={`${num(p.dumps_per_day)} × ${p.avg_dump_gb} GB`}
                note={`≈ ${gb((p.dumps_per_day || 0) * (p.avg_dump_gb || 0))} a day`} tone="#b45309" />
          <Tile label="Video disk free" value={gb(disk.free_gb)}
                note={disk.used_pct != null ? `${disk.used_pct}% used of ${gb(disk.total_gb)}` : ""}
                tone={(disk.free_gb || 0) < FOOTAGE_GUARD_GB ? "#b91c1c" : "#15803d"} />
        </div>
      </div>

      <div style={card}>
        <div style={h}>Retention</div>
        <div style={{ display: "flex", flexDirection: "column", gap: 12, fontSize: 13, marginTop: 8 }}>
          <label style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            Keep backups for
            <input type="number" min={lim.min_keep_days || 7} max={lim.max_keep_days || 3650} style={inp}
                   value={form.keep_days} disabled={readOnly}
                   onChange={e => setForm(f => ({ ...f, keep_days: e.target.value }))} />
            days, counted back from the latest backup's day
            <span style={{ color: "#94a3b8", fontSize: 12 }}>(minimum {lim.min_keep_days || 7})</span>
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            Keep every 30-min backup for the latest
            <input type="number" min={0} max={Number(form.keep_days) || 0} style={inp}
                   value={form.daily_after_days} disabled={readOnly}
                   onChange={e => setForm(f => ({ ...f, daily_after_days: e.target.value }))} />
            days; older days keep one backup per day
            <span style={{ color: "#94a3b8", fontSize: 12 }}>(0 = keep every backup)</span>
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            Delete at most
            <input type="number" min={lim.min_per_run || 1} max={lim.max_per_run_cap || 5000} style={inp}
                   value={form.max_per_run} disabled={readOnly} data-f="max_per_run"
                   onChange={e => setForm(f => ({ ...f, max_per_run: e.target.value }))} />
            backups per run
            <span style={{ color: "#94a3b8", fontSize: 12 }}>
              ({lim.min_per_run || 1}–{num(lim.max_per_run_cap || 5000)}; a run also stops after {lim.time_budget_min || 12} min)
            </span>
          </label>
          <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
            Run the auto-delete
            <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <input type="radio" name="dbret-when" checked={!daily} disabled={readOnly} data-f="every"
                     onChange={() => setForm(f => ({ ...f, run_mode: "every" }))} />
              after every backup (every 30 min)
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <input type="radio" name="dbret-when" checked={daily} disabled={readOnly} data-f="daily"
                     onChange={() => setForm(f => ({ ...f, run_mode: "daily" }))} />
              once a day at
            </label>
            <select value={form.run_at} disabled={readOnly || !daily} data-f="run_at"
                    onChange={e => setForm(f => ({ ...f, run_at: e.target.value }))}
                    style={{ ...inp, width: 86, opacity: daily ? 1 : 0.5 }}>
              {!TIMES.includes(form.run_at) && <option value={form.run_at}>{form.run_at}</option>}
              {TIMES.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
          </div>
          <label style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <input type="checkbox" checked={!!form.enabled} disabled={readOnly}
                   onChange={e => setForm(f => ({ ...f, enabled: e.target.checked }))} />
            <b>Auto-delete old backups</b>
            <span style={{ color: "#64748b", fontSize: 12 }}>
              — {whenTxt}, at most {num(perRun)} files per run
            </span>
          </label>
        </div>

        <div style={{ marginTop: 14, padding: "10px 12px", borderRadius: 8, background: "#f8fafc",
                      border: "1px solid #e2e8f0", fontSize: 13, lineHeight: 1.6 }}>
          <div>
            With {d.preview_for.keep_days} days
            {d.preview_for.daily_after_days ? ` (every backup for ${d.preview_for.daily_after_days} days, then one per day)` : ""}:
            {" "}<b style={{ color: p.delete_files ? "#b91c1c" : "#15803d" }}>
              {p.delete_files ? `${num(p.delete_files)} backups (${gb(p.delete_gb)}) to delete` : "nothing to delete"}
            </b>
            {p.delete_files ? `, everything before ${day(p.oldest_kept)}` : ""}.
            {" "}Keeps {num(p.keep_files)} backups ({gb(p.keep_gb)}) from {when(p.oldest_kept)}.
          </div>
          {p.delete_files > 0 && (
            <div>At {num(perRun)} per run, {whenTxt}: {runsTxt}.</div>
          )}
          <div>
            Size once {d.preview_for.keep_days} days are full: <b>≈ {gb(p.projected_gb)}</b> at today's backup size.
          </div>
          {eatsFootage && (
            <div style={{ color: "#b91c1c", fontWeight: 600 }}>
              That is {gb(growth)} more than today's kept backups, but only {gb(Math.max(0, headroom))} is
              free above the 2 TB the camera footage guard keeps. The disk would fill, and the guard would delete
              camera footage to make room. Use fewer days or keep one backup per day after the latest few days.
            </div>
          )}
          {!form.enabled && p.delete_files > 0 && (
            <div style={{ color: "#64748b" }}>Auto-delete is OFF, so nothing is deleted. This is a preview only.</div>
          )}
        </div>

        {!readOnly && !pwSet && (
          <div style={{ marginTop: 14, color: "#b91c1c", fontSize: 13, fontWeight: 600 }}>
            Set the Delete password in Settings first. It is needed to change these settings.
          </div>
        )}
        {!readOnly && (
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 14, flexWrap: "wrap" }}>
            <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
              Delete password
              <input type="password" autoComplete="new-password" value={pw} data-f="pw"
                     disabled={saving || !pwSet} placeholder={dirty ? "needed to save" : ""}
                     onChange={e => { setPw(e.target.value); setPwErr(""); }}
                     onKeyDown={e => { if (e.key === "Enter" && dirty && pw && !saving) save(); }}
                     style={{ ...inp, width: 170, borderColor: pwErr ? "#b91c1c" : "#cbd5e1" }} />
            </label>
            <button onClick={save} disabled={!canSave} data-f="save"
                    style={{ background: canSave ? "#1e40af" : "#94a3b8", color: "#fff", border: "none", borderRadius: 8,
                             padding: "9px 22px", fontWeight: 700, cursor: canSave ? "pointer" : "default" }}>
              {saving ? "Saving…" : "Save"}
            </button>
            {pwErr && <span style={{ fontSize: 12, color: "#b91c1c", fontWeight: 600 }}>{pwErr}</span>}
            <span style={{ fontSize: 12, color: "#94a3b8" }}>
              {s.saved ? `Last saved by ${s.updated_by || "—"} · ${when(s.updated_at)}` : "Not saved yet — defaults shown (60 days, auto-delete OFF)."}
            </span>
          </div>
        )}
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(420px,1fr))", gap: 16 }}>
        <div style={card}>
          <div style={h}>Backups per day</div>
          <div style={sub}>Rows in red would be deleted (fully or partly) with the values above.</div>
          <div style={{ maxHeight: 380, overflow: "auto", border: "1px solid #e2e8f0", borderRadius: 8 }}>
            <table style={{ width: "100%", borderCollapse: "collapse" }}>
              <thead><tr>
                <th style={th}>Day</th><th style={{ ...th, textAlign: "right" }}>Backups</th>
                <th style={{ ...th, textAlign: "right" }}>Size</th><th style={{ ...th, textAlign: "right" }}>To delete</th>
              </tr></thead>
              <tbody>
                {p.days.map(r => (
                  <tr key={r.day} style={{ background: r.delete_files ? "#fef2f2" : undefined }}>
                    <td style={td}>{day(r.day)}</td>
                    <td style={{ ...td, textAlign: "right" }}>{num(r.files)}</td>
                    <td style={{ ...td, textAlign: "right" }}>{gb(r.gb)}</td>
                    <td style={{ ...td, textAlign: "right", color: r.delete_files ? "#b91c1c" : "#94a3b8" }}>
                      {r.delete_files ? `${num(r.delete_files)} · ${gb(r.delete_gb)}` : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div style={card}>
          <div style={h}>Recent activity</div>
          <div style={sub}>Setting changes and the backup job's deletions.</div>
          {d.log.length === 0 ? (
            <div style={{ fontSize: 12, color: "#94a3b8" }}>Nothing yet.</div>
          ) : (
            <div style={{ maxHeight: 380, overflow: "auto", border: "1px solid #e2e8f0", borderRadius: 8 }}>
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead><tr><th style={th}>When</th><th style={th}>What</th><th style={th}>By</th></tr></thead>
                <tbody>
                  {d.log.map((r, i) => (
                    <tr key={i}>
                      <td style={{ ...td, whiteSpace: "nowrap" }}>{when(r.ts)}</td>
                      <td style={td}>
                        {r.kind === "settings"
                          ? `Saved: ${r.keep_days} days${r.daily_after_days ? `, every backup for ${r.daily_after_days} days` : ""} · ${
                              /per run/.test(r.note || "") ? r.note : `auto-delete ${r.enabled ? "ON" : "OFF"}`}`
                          : `Deleted ${num(r.deleted_files)} backup(s), ${gb((r.freed_bytes || 0) / 1e9)} freed`}
                        {r.kind !== "settings" && r.note ? ` · ${r.note}` : ""}
                      </td>
                      <td style={td}>{r.by_user || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// components/RejectDialog.jsx — 2026-11-28 (operator): "Jis bhi sheet pe approval ka button hai uspe
// reject ka bhi button de de and jab user reject kare toh reason input kare ki kyon reject kiya hai".
// One pop-up for every sheet's ✕ Reject: the reason is required (3+ characters); onSubmit(reason)
// returns a promise — its error is shown here and the pop-up stays open.
import { useEffect, useRef, useState } from "react";

export default function RejectDialog({ title = "Reject", what = "", onCancel, onSubmit }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const ref = useRef(null);
  useEffect(() => { try { ref.current && ref.current.focus(); } catch { /* ignore */ } }, []);
  useEffect(() => {
    const k = (e) => { if (e.key === "Escape" && !busy) onCancel && onCancel(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [busy, onCancel]);
  const ok = reason.trim().length >= 3;
  const go = async () => {
    if (!ok || busy) return;
    setBusy(true); setErr("");
    try {
      await onSubmit(reason.trim());
    } catch (e) {
      setErr((e && e.message) || "Could not reject");
      setBusy(false);
    }
  };
  return (
    <div role="dialog" aria-label={title} data-reject-dialog
         onClick={(e) => { e.stopPropagation(); if (e.target === e.currentTarget && !busy) onCancel && onCancel(); }}
         style={{ position: "fixed", inset: 0, zIndex: 20000, background: "rgba(15,23,42,.55)", display: "flex",
                  alignItems: "center", justifyContent: "center", padding: 16 }}>
      <div style={{ width: "100%", maxWidth: 440, background: "#fff", borderRadius: 12, boxShadow: "0 20px 50px rgba(0,0,0,.35)",
                    padding: "16px 16px 14px", fontFamily: "inherit", boxSizing: "border-box" }}>
        <div style={{ fontSize: 16, fontWeight: 800, color: "#0f172a" }}>{title}</div>
        {what && <div style={{ fontSize: 12.5, color: "#475569", marginTop: 3 }}>{what}</div>}
        <label style={{ display: "block", fontSize: 12.5, fontWeight: 700, color: "#334155", marginTop: 12 }}>
          Reason for rejecting
          <textarea ref={ref} value={reason} rows={3} maxLength={300} disabled={busy}
                    onChange={(e) => setReason(e.target.value)}
                    placeholder="What should be corrected?"
                    style={{ display: "block", width: "100%", boxSizing: "border-box", marginTop: 5, padding: "8px 10px",
                             fontSize: 14, fontFamily: "inherit", border: "1px solid #cbd5e1", borderRadius: 8, resize: "vertical" }} />
        </label>
        <div style={{ fontSize: 11.5, color: "#64748b", marginTop: 4 }}>
          The sheet goes back with this reason; it comes again after it is corrected and sent again.</div>
        {err && <div style={{ fontSize: 12.5, fontWeight: 700, color: "#b91c1c", marginTop: 8 }}>{err}</div>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 14 }}>
          <button type="button" onClick={() => !busy && onCancel && onCancel()} disabled={busy}
                  style={{ padding: "8px 14px", borderRadius: 8, fontSize: 13.5, fontWeight: 700, cursor: "pointer",
                           fontFamily: "inherit", border: "1px solid #cbd5e1", background: "#fff", color: "#334155" }}>Cancel</button>
          <button type="button" onClick={go} disabled={!ok || busy} data-reject-submit
                  style={{ padding: "8px 16px", borderRadius: 8, fontSize: 13.5, fontWeight: 800, fontFamily: "inherit",
                           cursor: !ok || busy ? "not-allowed" : "pointer", border: "1px solid #b91c1c",
                           background: !ok ? "#fca5a5" : "#dc2626", color: "#fff" }}>
            {busy ? "Rejecting…" : "✕ Reject"}</button>
        </div>
      </div>
    </div>
  );
}

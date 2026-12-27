// Ported from the Red Bin portal (src/components/reused-parts-notice.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
import { rbFetch } from "./rbShim";
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
const fmt = (iso) => new Date(iso).toLocaleDateString("en-GB", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric" });
function ReusedPartsNotice({ codes, excludeRecordId }) {
  const [hits, setHits] = useState(null);
  const [open, setOpen] = useState(true);
  const key = codes.filter(Boolean).join("|");
  useEffect(() => {
    if (!key) return;
    let alive = true;
    const qs = new URLSearchParams({ barcode: key });
    if (excludeRecordId) qs.set("exclude", excludeRecordId);
    rbFetch(`/api/redbin/fitments?${qs}`, { cache: "no-store" }).then((r) => r.ok ? r.json() : null).then((d) => {
      if (alive && d?.reused?.length) {
        setHits(d.reused);
        setOpen(true);
      }
    }).catch(() => null);
    return () => {
      alive = false;
    };
  }, [key, excludeRecordId]);
  if (!hits?.length || !open || typeof document === "undefined") return null;
  return createPortal(
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/60 p-3" onClick={() => setOpen(false)}>
      <div className="w-full max-w-lg overflow-hidden rounded-2xl bg-white shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="bg-amber-500 px-4 py-3 text-white">
          <p className="text-[12px] font-extrabold uppercase tracking-wide">For information</p>
          <h3 className="text-[18px] font-extrabold">♻ This assembly has reused Red Bin parts</h3>
        </div>
        <div className="p-4 text-[14px] text-slate-800">
          <p className="mb-2 text-slate-600">It already holds {hits.length} dismantled part{hits.length === 1 ? "" : "s"} that came back from an earlier rejection:</p>
          <ul className="space-y-1.5">
            {hits.map((h, i) => <li key={i} className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2">
                <b>{h.part}{h.qty > 1 ? ` \xD7${h.qty}` : ""}</b>
                <span className="block text-[13px] text-slate-600">from <span className="font-mono font-bold text-red-700">{h.fromPiece}</span>{h.fromDefect ? ` \xB7 ${h.fromDefect}` : ""} · rejected {fmt(h.fromDate)} · fitted {fmt(h.fittedAt)} · EOL {h.eol ?? "pending"}</span>
              </li>)}
          </ul>
          <div className="mt-3 text-right">
            <button type="button" onClick={() => setOpen(false)} className="rounded-lg bg-slate-900 px-5 py-2 font-bold text-white hover:bg-slate-700">OK</button>
          </div>
        </div>
      </div>
    </div>,
    document.body
  );
}
export {
  ReusedPartsNotice as default
};

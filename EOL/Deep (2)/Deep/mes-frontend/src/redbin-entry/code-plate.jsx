// Ported from the Red Bin portal (src/components/code-plate.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
import { useEffect, useRef, useState } from "react";
function CodePlate({ code, kind, part }) {
  const canvasRef = useRef(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const { DataMatrixWriter, QRCodeWriter, BarcodeFormat, EncodeHintType } = await import("@zxing/library");
        const hints = /* @__PURE__ */ new Map();
        const m = kind === "qr" ? (hints.set(EncodeHintType.MARGIN, 0), new QRCodeWriter().encode(code, BarcodeFormat.QR_CODE, 0, 0, hints)) : (hints.set(EncodeHintType.DATA_MATRIX_SHAPE, 1), new DataMatrixWriter().encode(code, BarcodeFormat.DATA_MATRIX, 0, 0, hints));
        const c = canvasRef.current;
        if (cancelled || !c) return;
        const w = m.getWidth(), h = m.getHeight();
        const px = Math.max(2, Math.floor(110 / Math.max(w, h)));
        c.width = w * px;
        c.height = h * px;
        const g = c.getContext("2d");
        if (!g) return;
        g.fillStyle = "#3A3F45";
        g.fillRect(0, 0, c.width, c.height);
        g.fillStyle = "#D9DCE0";
        for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (m.get(x, y)) g.fillRect(x * px, y * px, px, px);
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [code, kind]);
  return <div className="mt-3 flex flex-col items-center">
      <div className="inline-flex flex-col items-center rounded-xl bg-[#4A5057] px-5 py-3 shadow-inner">
        {!failed && <canvas ref={canvasRef} className="block" aria-label={`Code ${code}`} />}
        <div className="mt-1.5 max-w-[300px] break-all font-mono text-[15px] font-semibold tracking-[0.15em] text-[#E4E7EA]">{code}</div>
      </div>
      {part && <p className="mt-1 text-[12px] text-slate-500">{part}</p>}
    </div>;
}
export {
  CodePlate
};

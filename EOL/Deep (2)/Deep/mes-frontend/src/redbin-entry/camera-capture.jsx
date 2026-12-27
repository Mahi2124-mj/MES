// Ported from the Red Bin portal (src/components/camera-capture.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
import { useEffect, useRef, useState } from "react";
function CameraCapture({
  open,
  onCapture,
  onClose,
  title = "Photograph the rejected part",
  captureLabel = "\u{1F4F7} Capture",
  fileName = "rejected-part",
  stamp
}) {
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setError("");
    setReady(false);
    (async () => {
      if (!window.isSecureContext) {
        setError("Camera needs HTTPS. Open the app over https:// (or localhost) to capture.");
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        setError("This browser / device does not support camera access.");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" } },
          audio: false
        });
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        streamRef.current = stream;
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          await videoRef.current.play().catch(() => {
          });
          setReady(true);
        }
      } catch {
        setError("Could not open the camera. Allow camera permission and try again.");
      }
    })();
    return () => {
      cancelled = true;
      streamRef.current?.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    };
  }, [open]);
  function snap() {
    const video = videoRef.current;
    if (!video || !video.videoWidth) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    if (stamp?.length) {
      const size = Math.max(13, Math.round(canvas.width * 0.021));
      const lineH = Math.round(size * 1.45);
      const pad = Math.round(size * 0.6);
      const bandH = stamp.length * lineH + pad * 2;
      ctx.fillStyle = "rgba(15,23,42,0.78)";
      ctx.fillRect(0, canvas.height - bandH, canvas.width, bandH);
      ctx.font = `bold ${size}px Consolas, "Courier New", monospace`;
      ctx.textBaseline = "top";
      ctx.fillStyle = "#ffffff";
      stamp.forEach((line, i) => {
        ctx.fillText(line, pad, canvas.height - bandH + pad + i * lineH);
      });
    }
    canvas.toBlob(
      (blob) => {
        if (!blob) return;
        const file = new File([blob], `${fileName}-${Date.now()}.jpg`, { type: "image/jpeg" });
        onCapture(file);
        onClose();
      },
      "image/jpeg",
      0.9
    );
  }
  if (!open) return null;
  return <div className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-xl shadow-2xl w-full max-w-lg overflow-hidden" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between px-4 py-2.5 border-b border-slate-200">
          <h3 className="font-bold text-slate-800 text-sm">{title}</h3>
          <button onClick={onClose} aria-label="Back" title="Back" className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1 text-[13px] font-semibold text-slate-600 hover:bg-slate-50 shrink-0"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M15 18l-6-6 6-6" /></svg>Back</button>
        </div>
        <div className="bg-black aspect-video flex items-center justify-center">
          {error ? <p className="text-red-300 text-sm text-center px-6">{error}</p> : <video ref={videoRef} className="w-full h-full object-contain" muted playsInline />}
        </div>
        <div className="flex items-center justify-center gap-3 px-4 py-3">
          <button onClick={onClose} className="text-sm font-medium text-slate-600 hover:text-slate-800 px-4 py-2">Cancel</button>
          <button
    onClick={snap}
    disabled={!ready || !!error}
    className="bg-red-600 hover:bg-red-700 text-white font-semibold text-sm px-6 py-2 rounded-lg disabled:opacity-40"
  >
            {captureLabel}
          </button>
        </div>
      </div>
    </div>;
}
export {
  CameraCapture as default
};

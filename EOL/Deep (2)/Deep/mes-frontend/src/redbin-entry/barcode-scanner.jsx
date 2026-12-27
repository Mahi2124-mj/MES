// Ported from the Red Bin portal (src/components/barcode-scanner.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
import { useEffect, useRef, useState } from "react";
const KEEP_MS = 3 * 60 * 1e3;
let keptStream = null;
let keptTimer = null;
function takeKeptStream() {
  if (keptTimer) {
    clearTimeout(keptTimer);
    keptTimer = null;
  }
  const s = keptStream;
  keptStream = null;
  if (s && s.getVideoTracks().some((t) => t.readyState === "live")) {
    s.getTracks().forEach((t) => {
      t.enabled = true;
    });
    return s;
  }
  s?.getTracks().forEach((t) => t.stop());
  return null;
}
function keepStream(s) {
  if (keptStream && keptStream !== s) keptStream.getTracks().forEach((t) => t.stop());
  s.getTracks().forEach((t) => {
    t.enabled = false;
  });
  keptStream = s;
  if (keptTimer) clearTimeout(keptTimer);
  keptTimer = setTimeout(() => {
    keptStream?.getTracks().forEach((t) => t.stop());
    keptStream = null;
    keptTimer = null;
  }, KEEP_MS);
}
function enhancedCentre(src, frac) {
  const sw = Math.max(1, Math.round(src.width * frac));
  const sh = Math.max(1, Math.round(src.height * frac));
  const sx = Math.round((src.width - sw) / 2);
  const sy = Math.round((src.height - sh) / 2);
  const scale = Math.min(4, Math.max(1, 1600 / sw));
  const out = document.createElement("canvas");
  out.width = Math.round(sw * scale);
  out.height = Math.round(sh * scale);
  const c = out.getContext("2d", { willReadFrequently: true });
  c.imageSmoothingEnabled = true;
  c.imageSmoothingQuality = "high";
  c.drawImage(src, sx, sy, sw, sh, 0, 0, out.width, out.height);
  const img = c.getImageData(0, 0, out.width, out.height);
  const d = img.data;
  const hist = new Uint32Array(256);
  for (let i = 0; i < d.length; i += 4) {
    const g = d[i] * 77 + d[i + 1] * 150 + d[i + 2] * 29 >> 8;
    d[i] = g;
    hist[g]++;
  }
  const n = d.length / 4;
  let lo = 0, hi = 255, acc = 0;
  for (; lo < 255; lo++) {
    acc += hist[lo];
    if (acc > n * 0.01) break;
  }
  acc = 0;
  for (; hi > 0; hi--) {
    acc += hist[hi];
    if (acc > n * 0.01) break;
  }
  const span = Math.max(1, hi - lo);
  for (let i = 0; i < d.length; i += 4) {
    const v = Math.max(0, Math.min(255, (d[i] - lo) * 255 / span));
    d[i] = d[i + 1] = d[i + 2] = v;
  }
  return img;
}
function BarcodeScanner({
  onDetected,
  onClose
}) {
  const videoRef = useRef(null);
  const controlsRef = useRef(null);
  const streamRef = useRef(null);
  const rafRef = useRef(null);
  const doneRef = useRef(false);
  const detectorRef = useRef(null);
  const readerRef = useRef(null);
  const wasmReadRef = useRef(null);
  const canvasRef = useRef(null);
  const fileInputRef = useRef(null);
  const [engine, setEngine] = useState("");
  const [res, setRes] = useState("");
  const [busy, setBusy] = useState(false);
  const [torchOn, setTorchOn] = useState(false);
  const [torchSupported, setTorchSupported] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [zoomRange, setZoomRange] = useState(null);
  const [error, setError] = useState(null);
  const [status, setStatus] = useState("Starting camera\u2026");
  function stopAll() {
    if (rafRef.current != null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    controlsRef.current?.stop();
    controlsRef.current = null;
    if (streamRef.current) keepStream(streamRef.current);
    streamRef.current = null;
  }
  function finish(text) {
    if (doneRef.current || !text) return;
    doneRef.current = true;
    stopAll();
    onDetected(text.trim());
  }
  useEffect(() => {
    let cancelled = false;
    async function start() {
      const host = typeof location !== "undefined" ? location.hostname : "";
      const localish = host === "localhost" || host === "127.0.0.1";
      if (typeof window !== "undefined" && !window.isSecureContext && !localish) {
        setError(
          `Camera needs a secure (HTTPS) connection. This portal is open over http://${host}, so the browser blocks the camera here. Use the hand scanner, or open the portal over HTTPS (see the "Tablet HTTPS" start file).`
        );
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        setError("This browser / device does not support camera access.");
        return;
      }
      let stream;
      const kept = takeKeptStream();
      try {
        stream = kept ?? await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 }, height: { ideal: 1080 } }
        });
      } catch (e) {
        const name = e?.name;
        if (name === "NotAllowedError" || name === "SecurityError") setError("Camera permission was denied. Allow camera access in the browser, then try again.");
        else if (name === "NotFoundError" || name === "OverconstrainedError") setError("No usable camera was found on this device.");
        else setError("Could not start the camera. Please use the hand scanner instead.");
        return;
      }
      if (cancelled) {
        keepStream(stream);
        return;
      }
      streamRef.current = stream;
      const video = videoRef.current;
      if (!video) {
        stopAll();
        return;
      }
      video.srcObject = stream;
      try {
        await video.play();
      } catch {
      }
      const track0 = stream.getVideoTracks()[0];
      const caps = track0?.getCapabilities?.();
      if (caps?.torch) setTorchSupported(true);
      if (caps?.zoom) setZoomRange({ min: caps.zoom.min, max: caps.zoom.max, step: caps.zoom.step ?? 0.1 });
      try {
        await track0?.applyConstraints({ advanced: [{ focusMode: "continuous" }] });
      } catch {
      }
      const st = track0?.getSettings?.();
      if (st?.width && st?.height) setRes(`${st.width}\xD7${st.height}`);
      const w = window;
      let detector = null;
      try {
        if (w.BarcodeDetector?.getSupportedFormats) {
          const supported = (await w.BarcodeDetector.getSupportedFormats()).filter((f) => f !== "unknown");
          if (supported.length) detector = new w.BarcodeDetector({ formats: supported });
        }
      } catch {
      }
      detectorRef.current = detector;
      try {
        const zx = await import("zxing-wasm/reader");
        await zx.prepareZXingModule({
          overrides: { locateFile: (path) => path.endsWith(".wasm") ? "/rb/zxing/zxing_reader.wasm" : path },
          fireImmediately: true
        });
        wasmReadRef.current = async (img) => {
          const results = await zx.readBarcodes(img, {
            formats: [],
            // every symbology — the rail carries Data Matrix, other parts differ
            tryHarder: true,
            tryRotate: true,
            tryInvert: true,
            tryDownscale: true,
            maxNumberOfSymbols: 1
          });
          const hit = results.find((r) => r.isValid && r.text);
          return hit ? hit.text : null;
        };
      } catch {
      }
      let reader = null;
      try {
        const { BrowserMultiFormatReader } = await import("@zxing/browser");
        const { DecodeHintType, BarcodeFormat } = await import("@zxing/library");
        const hints = /* @__PURE__ */ new Map();
        hints.set(DecodeHintType.POSSIBLE_FORMATS, [
          BarcodeFormat.DATA_MATRIX,
          BarcodeFormat.QR_CODE,
          BarcodeFormat.AZTEC,
          BarcodeFormat.PDF_417,
          BarcodeFormat.CODE_128,
          BarcodeFormat.CODE_39,
          BarcodeFormat.CODE_93,
          BarcodeFormat.CODABAR,
          BarcodeFormat.ITF,
          BarcodeFormat.EAN_13,
          BarcodeFormat.EAN_8,
          BarcodeFormat.UPC_A,
          BarcodeFormat.UPC_E
        ]);
        hints.set(DecodeHintType.TRY_HARDER, true);
        reader = new BrowserMultiFormatReader(hints);
        readerRef.current = reader;
        const controls = await reader.decodeFromVideoElement(video, (result) => {
          if (result) finish(result.getText());
        });
        if (cancelled) {
          controls.stop();
          return;
        }
        controlsRef.current = controls;
      } catch {
      }
      const engines = [wasmReadRef.current && "zxing-c++", detector && "device", reader && "zxing-js"].filter(Boolean);
      setEngine(engines.join(" + ") || "none");
      if (!engines.length) {
        setError("No code reader is available in this browser. Please use the hand scanner.");
        return;
      }
      setStatus("Auto-scanning\u2026 or tap Capture / Take Photo.");
      if (detector || wasmReadRef.current) {
        const canvas = document.createElement("canvas");
        canvasRef.current = canvas;
        const ctx = canvas.getContext("2d", { willReadFrequently: true });
        let frameNo = 0;
        const tick = async () => {
          if (cancelled || doneRef.current) return;
          if (video.videoWidth > 0 && ctx) {
            canvas.width = video.videoWidth;
            canvas.height = video.videoHeight;
            ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
            if (detector) {
              try {
                const codes = await detector.detect(canvas);
                if (codes?.length) {
                  finish(String(codes[0].rawValue));
                  return;
                }
              } catch {
              }
            }
            if (wasmReadRef.current) {
              try {
                frameNo += 1;
                const img = frameNo % 3 === 0 ? enhancedCentre(canvas, frameNo % 6 === 0 ? 0.3 : 0.55) : ctx.getImageData(0, 0, canvas.width, canvas.height);
                const text = await wasmReadRef.current(img);
                if (text) {
                  finish(text);
                  return;
                }
              } catch {
              }
            }
          }
          rafRef.current = requestAnimationFrame(tick);
        };
        rafRef.current = requestAnimationFrame(tick);
      }
    }
    start();
    return () => {
      cancelled = true;
      stopAll();
    };
  }, []);
  async function toggleTorch() {
    const track = streamRef.current?.getVideoTracks()[0];
    if (!track) return;
    const next = !torchOn;
    try {
      await track.applyConstraints({ advanced: [{ torch: next }] });
      setTorchOn(next);
    } catch {
    }
  }
  async function applyZoom(z) {
    const track = streamRef.current?.getVideoTracks()[0];
    if (!track) return;
    setZoom(z);
    try {
      await track.applyConstraints({ advanced: [{ zoom: z }] });
    } catch {
    }
  }
  async function refocus() {
    const track = streamRef.current?.getVideoTracks()[0];
    if (!track) return;
    try {
      await track.applyConstraints({ advanced: [{ focusMode: "single-shot" }] });
      await track.applyConstraints({ advanced: [{ focusMode: "continuous" }] });
    } catch {
    }
  }
  async function decodeCanvas(canvas) {
    const ok = await decodeCanvasPlain(canvas);
    if (ok || !wasmReadRef.current) return ok;
    for (const frac of [0.55, 0.3]) {
      try {
        const text = await wasmReadRef.current(enhancedCentre(canvas, frac));
        if (text) {
          finish(text);
          return true;
        }
      } catch {
      }
    }
    return false;
  }
  async function decodeCanvasPlain(canvas) {
    if (wasmReadRef.current) {
      try {
        const ctx = canvas.getContext("2d", { willReadFrequently: true });
        const img = ctx?.getImageData(0, 0, canvas.width, canvas.height);
        if (img) {
          const text = await wasmReadRef.current(img);
          if (text) {
            finish(text);
            return true;
          }
        }
      } catch {
      }
    }
    if (detectorRef.current) {
      try {
        const codes = await detectorRef.current.detect(canvas);
        if (codes?.length) {
          finish(String(codes[0].rawValue));
          return true;
        }
      } catch {
      }
    }
    if (readerRef.current) {
      try {
        const r = readerRef.current.decodeFromCanvas(canvas);
        if (r) {
          finish(r.getText());
          return true;
        }
      } catch {
      }
    }
    return false;
  }
  async function captureAndScan() {
    if (doneRef.current || busy) return;
    setBusy(true);
    setStatus("Reading the captured photo\u2026");
    try {
      const video = videoRef.current;
      if (!video) return;
      const canvas = canvasRef.current ?? document.createElement("canvas");
      canvasRef.current = canvas;
      const track = streamRef.current?.getVideoTracks()[0];
      const IC = window.ImageCapture;
      let drew = false;
      if (track && IC) {
        try {
          const ic = new IC(track);
          let bmp;
          try {
            const blob = await ic.takePhoto();
            bmp = await createImageBitmap(blob);
          } catch {
            bmp = await ic.grabFrame();
          }
          canvas.width = bmp.width;
          canvas.height = bmp.height;
          canvas.getContext("2d")?.drawImage(bmp, 0, 0);
          drew = true;
        } catch {
        }
      }
      if (!drew) {
        if (video.videoWidth === 0) {
          setStatus("Camera not ready yet \u2014 try again.");
          return;
        }
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        canvas.getContext("2d")?.drawImage(video, 0, 0, canvas.width, canvas.height);
      }
      const ok = await decodeCanvas(canvas);
      if (!ok) setStatus("No code found \u2014 fill the red box, turn Torch on, hold steady, tap Capture again.");
    } finally {
      setBusy(false);
    }
  }
  async function onPickedPhoto(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || doneRef.current) return;
    setBusy(true);
    setStatus("Reading photo\u2026");
    try {
      const bmp = await createImageBitmap(file);
      const canvas = canvasRef.current ?? document.createElement("canvas");
      canvasRef.current = canvas;
      canvas.width = bmp.width;
      canvas.height = bmp.height;
      canvas.getContext("2d")?.drawImage(bmp, 0, 0);
      const ok = await decodeCanvas(canvas);
      if (!ok) setStatus("No code found in that photo \u2014 get closer, fill the frame, retake.");
    } catch {
      setStatus("Could not read that photo.");
    } finally {
      setBusy(false);
    }
  }
  return <div
    className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4"
    onClick={onClose}
  >
      <div
    className="bg-white rounded-xl shadow-2xl w-full max-w-md overflow-hidden"
    onClick={(e) => e.stopPropagation()}
  >
        <div className="flex items-center justify-between px-4 py-2.5 border-b border-slate-200">
          <h3 className="font-semibold text-slate-800 text-sm">📷 Scan QR / Bar Code</h3>
          <button onClick={onClose} aria-label="Back" title="Back" className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1 text-[13px] font-semibold text-slate-600 hover:bg-slate-50 shrink-0"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M15 18l-6-6 6-6" /></svg>Back</button>
        </div>

        <div className="relative bg-black aspect-[4/3] flex items-center justify-center cursor-pointer" onClick={refocus} title="Tap to refocus">
          <video ref={videoRef} className="w-full h-full object-cover" muted playsInline />
          {!error && <>
              <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
                <div className="h-[94%] aspect-square border-2 border-red-500 rounded-lg shadow-[0_0_0_9999px_rgba(0,0,0,0.35)]" />
              </div>
              {torchSupported && <button
    type="button"
    onClick={(e) => {
      e.stopPropagation();
      toggleTorch();
    }}
    title="Torch — helps on shiny / dark metal marks"
    className={`absolute top-2 right-2 rounded-full px-3 py-1.5 text-xs font-bold shadow ${torchOn ? "bg-amber-400 text-slate-900" : "bg-black/50 text-white"}`}
  >🔦 {torchOn ? "On" : "Off"}</button>}
              {zoomRange && zoomRange.max > zoomRange.min && <div className="absolute bottom-2 left-3 right-3 flex items-center gap-2 bg-black/40 rounded-full px-3 py-1" onClick={(e) => e.stopPropagation()}>
                  <span className="text-white text-[12px] font-semibold">Zoom</span>
                  <input type="range" min={zoomRange.min} max={zoomRange.max} step={zoomRange.step} value={zoom} onChange={(e) => applyZoom(Number(e.target.value))} className="flex-1 accent-red-500" />
                </div>}
            </>}
        </div>

        {!error && <div className="px-4 pt-3 grid grid-cols-2 gap-2">
            <button
    type="button"
    onClick={captureAndScan}
    disabled={busy}
    className="col-span-2 rounded-lg bg-red-600 px-3 py-2.5 text-sm font-bold text-white shadow hover:bg-red-700 disabled:opacity-60"
  >
              {busy ? "Reading\u2026" : "\u{1F4F8} Capture & Scan"}
            </button>
            <button
    type="button"
    onClick={() => fileInputRef.current?.click()}
    disabled={busy}
    className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-60"
  >
              🖼️ Take Photo
            </button>
            {torchSupported && <button
    type="button"
    onClick={toggleTorch}
    className={`rounded-lg border px-3 py-2 text-xs font-semibold ${torchOn ? "border-amber-400 bg-amber-50 text-amber-700" : "border-slate-300 text-slate-700 hover:bg-slate-50"}`}
  >
                🔦 Torch {torchOn ? "On" : "Off"}
              </button>}
            <input ref={fileInputRef} type="file" accept="image/*" capture="environment" className="hidden" onChange={onPickedPhoto} />
          </div>}

        <div className="px-4 py-3">
          {error ? <p className="text-sm text-red-600">{error}</p> : <>
              <p className="text-xs text-slate-500">{status}</p>
              <p className="text-[12px] text-slate-400 mt-0.5">
                {engine ? `engine: ${engine}` : ""}{engine && res ? " \xB7 " : ""}{res ? `camera: ${res}` : ""}
              </p>
              <p className="text-[12px] text-slate-400">Tip: fill the red box with the code, turn Torch on for etched metal, then tap Capture. If it still won&apos;t read, use Take Photo (device camera).</p>
            </>}
        </div>
      </div>
    </div>;
}
export {
  BarcodeScanner as default
};

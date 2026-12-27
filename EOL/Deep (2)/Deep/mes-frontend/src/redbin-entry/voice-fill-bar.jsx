// Ported from the Red Bin portal (src/components/voice-fill-bar.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
import { useEffect, useRef, useState } from "react";
const ERRORS = {
  "not-allowed": "Microphone is blocked \u2014 allow it for this site in the browser, then press the mic again.",
  "service-not-allowed": "Microphone is blocked \u2014 allow it for this site in the browser, then press the mic again.",
  "no-speech": "Nothing was heard \u2014 press the mic and speak.",
  "audio-capture": "No microphone found on this device.",
  network: "Voice needs an internet connection on this device."
};
function VoiceFillBar({ disabled, onHeard }) {
  const [supported, setSupported] = useState(null);
  const [listening, setListening] = useState(false);
  const [error, setError] = useState("");
  const [last, setLast] = useState(null);
  const [done, setDone] = useState([]);
  const recRef = useRef(null);
  const onHeardRef = useRef(onHeard);
  onHeardRef.current = onHeard;
  const queueRef = useRef(Promise.resolve());
  const aliveRef = useRef(true);
  useEffect(() => {
    const w = window;
    setSupported(!!(w.SpeechRecognition || w.webkitSpeechRecognition));
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      recRef.current?.abort();
    };
  }, []);
  function handle(alts) {
    queueRef.current = queueRef.current.then(async () => {
      await new Promise((done2) => requestAnimationFrame(() => setTimeout(done2, 0)));
      if (!aliveRef.current) return;
      const out = await onHeardRef.current(alts);
      if (!out) return;
      setLast(out);
      if (out.filled.length) {
        setDone((d) => [...d.filter((x) => !out.filled.some((f) => f.box === x.box)), ...out.filled]);
      }
    }).catch(() => {
    });
  }
  function toggle() {
    if (listening) {
      recRef.current?.stop();
      return;
    }
    const w = window;
    const SR = w.SpeechRecognition ?? w.webkitSpeechRecognition;
    if (!SR) return;
    setError("");
    const r = new SR();
    r.lang = "en-IN";
    r.interimResults = false;
    r.continuous = true;
    r.maxAlternatives = 3;
    r.onresult = (e) => {
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const res = e.results[i];
        if (!res.isFinal) continue;
        const alts = Array.from({ length: res.length }, (_, k) => res[k].transcript).filter((t) => t && t.trim());
        if (alts.length) handle(alts);
      }
    };
    r.onerror = (e) => {
      if (e.error && e.error !== "aborted" && e.error !== "no-speech") setError(ERRORS[e.error] ?? "Voice did not work \u2014 try again, or fill the boxes by hand.");
    };
    r.onend = () => setListening(false);
    recRef.current = r;
    try {
      r.start();
      setListening(true);
    } catch {
      setListening(false);
    }
  }
  const chip = "inline-block rounded-full px-2 py-0.5 text-[12px] font-bold leading-tight";
  return <section className={`rounded-lg border-2 border-indigo-400 bg-indigo-50 px-2.5 py-1.5 ${disabled ? "opacity-50 pointer-events-none" : ""}`}>
      <style>{`@keyframes vfb-pulse{50%{opacity:.5}} .vfb-on{animation:vfb-pulse 1s infinite} @media (prefers-reduced-motion:reduce){.vfb-on{animation:none}}`}</style>
      <div className="flex items-center gap-2.5">
        <button
    type="button"
    onClick={toggle}
    disabled={!supported}
    title={supported === false ? "Voice needs Chrome or Edge" : listening ? "Stop listening" : "Speak to fill"}
    aria-label={listening ? "Stop listening" : "Speak to fill"}
    className={`grid h-10 w-10 shrink-0 place-items-center rounded-full text-[20px] shadow disabled:opacity-40 ${listening ? "vfb-on bg-red-600 text-white" : "bg-red-600 text-white hover:bg-red-700"}`}
  >
          {listening ? "\u25A0" : "\u{1F3A4}"}
        </button>
        <div className="min-w-0 flex-1 leading-tight">
          <span className="text-[13px] font-extrabold text-indigo-900">Speak to fill</span>{" "}
          <span className="text-[12px] text-indigo-700">
            {supported === false ? "\u2014 voice needs Chrome or Edge; fill the boxes by hand." : listening ? last?.waiting ? <>— listening… now say the value for <b className="text-indigo-950">{last.waiting}</b>. Press ■ to stop.</> : "\u2014 listening\u2026 say a box name, then its value. Press \u25A0 to stop." : "\u2014 say the box name, then its value: \u201CProduction Line \u2026 Line 4\u201D, \u201CDefect \u2026 hard movement\u201D, \u201COperator \u2026 Hemraj\u201D. List boxes take only their own values; Operator, Line Leader, Why and Remark take the words as said (pause after Why / Remark)."}
          </span>
          {last && <span className="ml-1 text-[12px] text-indigo-500">(last heard: “{last.heard}”)</span>}
        </div>
      </div>
      {error && <p className="mt-1 text-[12.5px] font-semibold text-red-700">{error}</p>}
      {(done.length > 0 || last) && <div className="mt-1 flex flex-wrap gap-1">
          {done.map((f) => f.guess ? <span key={`f-${f.box}`} className={`${chip} bg-yellow-100 text-yellow-900`} title="Nothing matched exactly — the closest entry was filled. Change it if wrong.">≈ {f.box}: {f.value} — closest match, check</span> : <span key={`f-${f.box}`} className={`${chip} bg-green-100 text-green-800`}>✓ {f.box}: {f.value}</span>)}
          {last?.kept.map((k) => <span key={`k-${k.box}`} className={`${chip} bg-sky-100 text-sky-800`}>{k.box}: kept from scan ({k.value})</span>)}
          {last?.notInList.map((m) => <span key={`m-${m.box}`} className={`${chip} bg-amber-100 text-amber-800`}>
              {m.box}: “{m.heard}” {m.near.length ? `fits ${m.near.length} \u2014 pick by hand` : "is not in the list \u2014 pick by hand"}
            </span>)}
          {last?.typeByHand.map((t) => <span key={`t-${t}`} className={`${chip} bg-slate-200 text-slate-700`}>{t}: type by hand</span>)}
          {last && last.ignored.length > 0 && <span className={`${chip} bg-red-100 text-red-800`}>No box named before: {last.ignored.join(" ")}</span>}
        </div>}
    </section>;
}
export {
  VoiceFillBar as default
};

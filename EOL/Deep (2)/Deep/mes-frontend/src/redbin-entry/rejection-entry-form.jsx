// Ported from the Red Bin portal (src/components/rejection-entry-form.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
import { rbFetch, RB_EXTRA_LINKS } from "./rbShim";
import DateInput from "../components/DateInput";
import { scanOnlyAt, SCAN_ONLY_FROM, isTwoUaLine } from "./lib/station-order";
import { defectKey, similarDefects } from "./lib/defect-group";
import ReusedPartsNotice from "./reused-parts-notice";
import { CodePlate } from "./code-plate";
import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "./rbShim";
import { rescanAllowed } from "./lib/rescan-window";
import BarcodeScanner from "./barcode-scanner";
import CameraCapture from "./camera-capture";
import ZoneGlyph from "./zone-glyph";
import ErpName, { useErpMap, erpText } from "./erp-name";
import VoiceFillBar from "./voice-fill-bar";
import { defectGroupOf, isReclinerZone, isThinReclinerZone, zoneKey } from "./lib/zone-key";
import { speech, parseByBoxName } from "./lib/voice-match";
const COATED_AT_GREASING = { "7S105-X7P04-TB": "7S105-X7P03-TB" };
const CATEGORY_LABELS = { A: "Maru-A Defect", F: "Functional Defect", G: "General Defect" };
function defaultModeForZone(zoneName) {
  return /seat\s*slider/i.test(String(zoneName ?? "")) || isReclinerZone(zoneName) || isThinReclinerZone(zoneName) ? "SCAN" : "MANUAL";
}
const toTBD = (s) => s.replace(/TBDI/i, "TBD");
const SS_LINE_PART_TYPE = {
  "Line-1": "6W",
  "Line-2": "4W",
  "Line-3": "4W",
  "Line-4": "4W",
  "Line-5": "4W",
  "Line-6": "4W",
  "Line-8": "4W",
  "Line-9": "4W"
};
async function fetchStationLists(zone, machine, line) {
  const qs = new URLSearchParams({ zone });
  if (machine) qs.set("machine", machine);
  if (line) qs.set("line", line);
  const d = await rbFetch(`/api/station-parts?${qs.toString()}`).then((r) => r.ok ? r.json() : null);
  if (!d) return { defects: [], partNames: [] };
  const match = d.autoProcess ? (d.stations ?? []).filter((s) => s.process === d.autoProcess) : d.stations ?? [];
  const seatSlider = /seat\s*slider/i.test(zone);
  const finals = seatSlider ? (d.stations ?? []).filter((s) => /final\s*inspection/i.test(s.process)) : [];
  const partFrom = finals.length ? finals : match;
  return {
    defects: [...new Set(match.flatMap((s) => s.defects))],
    partNames: [...new Set(partFrom.flatMap((s) => s.partNames ?? []))]
  };
}
function buildStationPartOptions(stationPartNames, parts, zoneName, machineName) {
  if (!stationPartNames.length) return [];
  const ABBR = { inr: "inner", otr: "outer", sa: "subassy" };
  const toks = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim().split(" ").map((t) => ABBR[t] ?? t).filter(Boolean);
  const literal = /press\s*shop/i.test(zoneName);
  const resolve = (name) => {
    if (literal) return null;
    const A = new Set(toks(name));
    const hits = parts.filter((p) => {
      const B = new Set(toks(p.partName));
      let inter = 0;
      for (const t of A) if (B.has(t)) inter++;
      return inter / Math.min(A.size, B.size) >= 1;
    });
    const distinct = new Set(hits.map((p) => p.partName));
    const hit = distinct.size === 1 ? hits[0] : null;
    if (hit && (/greas/i.test(machineName) || /seat\s*slider/i.test(zoneName))) {
      const coated = parts.find((p) => p.partCode === COATED_AT_GREASING[hit.partCode]);
      if (coated) return coated;
    }
    return hit;
  };
  return stationPartNames.slice().sort().map((name) => {
    const p = resolve(name);
    return p ? { value: p.id, label: `${p.partName} (${p.partCode})`, free: false, name } : { value: `free:${name}`, label: name, free: true, name };
  });
}
const VOICE_BOX = {
  line: "Production Line",
  station: "Machine / Station",
  model: "Model",
  shift: "Shift",
  qty: "Reject Qty",
  plan: "Planned / Unplanned",
  part: "Part Name / Number",
  defect: "Defect",
  reason: "Rejection Reason (6M)",
  operator: "Operator",
  leader: "Production Line Leader",
  why: "Why?",
  remark: "Remark"
};
const VOICE_FREE_BOXES = [
  { key: "operator", aliases: ["operator name", "operator"], free: "name" },
  { key: "leader", aliases: ["production line leader", "line leader"], free: "name" },
  { key: "why", aliases: ["why"], free: "sentence" },
  { key: "remark", aliases: ["remarks", "remark"], free: "sentence" }
];
const VOICE_ALIASES = {
  line: ["production line", "line"],
  station: ["machine station", "machine", "station"],
  model: ["model"],
  part: ["part name number", "part name", "part number", "part"],
  shift: ["shift"],
  qty: ["reject qty", "rejection qty", "qty"],
  plan: ["planned unplanned rejection", "planned unplanned", "planned or unplanned", "rejection type"],
  defect: ["defect"],
  reason: ["rejection reason 6m", "rejection reason 6 m", "rejection reason", "reason", "6m", "6 m"]
};
const VOICE_TEXT_BOXES = [
  { key: "zone", label: "Zone (pick the tile)", aliases: ["zone"] },
  { key: "category", label: "Defect Category (follows the Defect)", aliases: ["defect category"] }
];
const BACK_DATE_DAYS = 1;
const IST_MS = 5.5 * 36e5;
const istToday = () => new Date(Date.now() + IST_MS).toISOString().slice(0, 10);
const istDaysAgo = (n) => new Date(Date.now() + IST_MS - n * 864e5).toISOString().slice(0, 10);
function RejectionEntryForm({
  session,
  zones,
  lines,
  machines,
  models,
  parts,
  shifts,
  defects,
  reasons,
  lineModelMap,
  zoneModelMap
}) {
  const [mode, setMode] = useState(
    defaultModeForZone(zones.find((z) => z.id === (session.zoneId ?? ""))?.name)
  );
  const [entryDate, setEntryDate] = useState(istToday);
  const [newModel, setNewModel] = useState(null);
  const [modelSaving, setModelSaving] = useState(false);
  const [modelErr, setModelErr] = useState("");
  const [addedModel, setAddedModel] = useState(null);
  const router = useRouter();
  async function addModel() {
    const name = (newModel ?? "").trim();
    if (!name || !form.zoneId) return;
    setModelSaving(true);
    setModelErr("");
    try {
      const res = await rbFetch("/api/redbin/add-model", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, zoneId: form.zoneId, lineName: lines.find((l) => l.id === form.productionLineId)?.name ?? "" })
      });
      const d = await res.json();
      if (!res.ok) {
        setModelErr(d.error ?? "Could not add the model.");
        return;
      }
      setAddedModel({ id: d.id, name: d.name });
      update("modelId", d.id);
      setNewModel(null);
      router.refresh();
    } catch {
      setModelErr("Could not add the model.");
    } finally {
      setModelSaving(false);
    }
  }
  const [entryTime, setEntryTime] = useState("");
  const backDated = entryDate !== istToday();
  const [form, setForm] = useState({
    batchCode: "",
    barcode: "",
    manualIdNote: "",
    zoneId: session.zoneId ?? "",
    shiftId: "",
    productionLineId: "",
    machineId: "",
    modelId: "",
    partId: "",
    partNameFree: "",
    // Reject Qty starts at 1 in both Scan and Manual Entry (user, 2026-10-07): one piece is by
    // far the usual case, and an empty box was one more thing to fill on every entry. The Line
    // Leader changes it by hand when it is more.
    qty: "1",
    defectCategory: "",
    defectId: "",
    customDefectName: "",
    customDefectCategory: "G",
    reasonId: "",
    rejectionWhy: "",
    operator: "",
    lineLeader: session.name ?? "",
    isRepeatedProblem: false,
    rejectionPlanType: "UNPLANNED",
    // Unplanned by default (user, 2026-10-24)
    rejectionPlanRemark: ""
  });
  const [photo, setPhoto] = useState(null);
  const [photoPreview, setPhotoPreview] = useState("");
  const [photoCameraOpen, setPhotoCameraOpen] = useState(false);
  const [message, setMessage] = useState(null);
  const [msgFromScan, setMsgFromScan] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [saved, setSaved] = useState(null);
  function plateInfo() {
    const zn = zones.find((z) => z.id === form.zoneId)?.name;
    const p = parts.find((x) => x.id === form.partId);
    return { part: p ? erpText(erpMap, p.partName, p.partCode) : form.partNameFree || null, codeKind: isReclinerZone(zn) ? "qr" : "datamatrix" };
  }
  const [autoFetched, setAutoFetched] = useState(false);
  const [autoFetchedNote, setAutoFetchedNote] = useState("");
  const [scanShiftHint, setScanShiftHint] = useState("");
  const [scannedLine, setScannedLine] = useState(null);
  const [scanPartName, setScanPartName] = useState(null);
  const [scanPartCandidates, setScanPartCandidates] = useState(null);
  const [scanSegments, setScanSegments] = useState(null);
  const [looking, setLooking] = useState(false);
  const [cameraOpen, setCameraOpen] = useState(null);
  const [lastRawScan, setLastRawScan] = useState(null);
  const scanInputRef = useRef(null);
  const [voiceMarks, setVoiceMarks] = useState({});
  const [voiceMiss, setVoiceMiss] = useState([]);
  const [voicePart, setVoicePart] = useState(null);
  const [voiceEpoch, setVoiceEpoch] = useState(0);
  const voiceRunRef = useRef(0);
  const scanLockRef = useRef(false);
  scanLockRef.current = mode === "SCAN" && autoFetched;
  const voicePendingRef = useRef(null);
  const [voiceWaiting, setVoiceWaiting] = useState(null);
  function clearVoice() {
    voiceRunRef.current += 1;
    voicePendingRef.current = null;
    setVoiceWaiting(null);
    setVoiceMarks({});
    setVoiceMiss([]);
    setVoicePart(null);
    setVoiceEpoch((n) => n + 1);
  }
  const [zoom, setZoom] = useState(1);
  const rootRef = useRef(null);
  const contentRef = useRef(null);
  useEffect(() => {
    const root = rootRef.current, content = contentRef.current;
    if (!root || !content) return;
    const fit = () => {
      const avail = root.clientHeight;
      const visual = content.getBoundingClientRect().height;
      if (!avail || !visual) return;
      const ratio = avail / visual;
      setZoom((z) => {
        let next = z;
        if (ratio < 0.999) next = Math.max(0.923, z * ratio * 0.985);
        else if (ratio > 1.06 && z < 1) next = Math.min(1, z * ratio * 0.99);
        return Math.abs(next - z) < 4e-3 ? z : next;
      });
    };
    fit();
    const id = setInterval(fit, 300);
    const ro = new ResizeObserver(fit);
    ro.observe(root);
    return () => {
      clearInterval(id);
      ro.disconnect();
    };
  }, []);
  function update(key, value) {
    setForm((f) => ({ ...f, [key]: value }));
  }
  const isPlanned = form.rejectionPlanType === "PLANNED";
  const lastSuggestedWhy = useRef("");
  const isPowerCut = (name) => /power\s*cut/i.test(name ?? "");
  const powerCutReasonId = reasons.find((r) => isPowerCut(r.name))?.id;
  async function onDefectChange(value) {
    if (value === "__OTHERS__") {
      setForm((f) => ({ ...f, defectId: "__OTHERS__", defectCategory: "", customDefectName: "", reasonId: f.reasonId === powerCutReasonId ? "" : f.reasonId }));
      return;
    }
    const d = defects.find((x) => x.id === value);
    const powerCut = isPowerCut(d?.name);
    setForm((f) => ({
      ...f,
      defectId: value,
      defectCategory: powerCut ? "G" : d?.category ?? "",
      customDefectName: "",
      reasonId: powerCut ? powerCutReasonId ?? f.reasonId : f.reasonId === powerCutReasonId ? "" : f.reasonId,
      ...powerCut ? { rejectionPlanType: "PLANNED", rejectionPlanRemark: f.rejectionPlanRemark.trim() ? f.rejectionPlanRemark : "Power cut" } : f.rejectionPlanRemark === "Power cut" ? { rejectionPlanType: "UNPLANNED", rejectionPlanRemark: "" } : {}
    }));
  }
  function onZoneChange(value) {
    clearVoice();
    stopCarry();
    const zoneName = zones.find((z) => z.id === value)?.name;
    setMode(defaultModeForZone(zoneName));
    if (zoneName && /seat\s*slider/i.test(zoneName)) setCameraOpen("scan");
    setForm((f) => {
      const shiftOk = !f.shiftId || shifts.some((s) => s.id === f.shiftId && (!s.zoneId || s.zoneId === value));
      return {
        ...f,
        zoneId: value,
        productionLineId: "",
        machineId: "",
        defectCategory: "",
        defectId: "",
        shiftId: shiftOk ? f.shiftId : "",
        // The defect is cleared, so a Power Cut reason (that defect's own) cannot stay.
        reasonId: f.reasonId === powerCutReasonId ? "" : f.reasonId
      };
    });
  }
  const lastDetailsRef = useRef(null);
  const carryRef = useRef(null);
  const [carry, setCarry] = useState(null);
  function snapshotDetails(token) {
    const f = form;
    lastDetailsRef.current = {
      productionLineId: f.productionLineId,
      machineId: f.machineId,
      modelId: f.modelId,
      shiftId: f.shiftId,
      qty: f.qty,
      defectCategory: f.defectCategory,
      defectId: f.defectId,
      customDefectName: f.customDefectName,
      customDefectCategory: f.customDefectCategory,
      reasonId: f.reasonId,
      rejectionWhy: f.rejectionWhy,
      operator: f.operator,
      lineLeader: f.lineLeader,
      isRepeatedProblem: f.isRepeatedProblem,
      rejectionPlanType: f.rejectionPlanType,
      rejectionPlanRemark: f.rejectionPlanRemark,
      token
    };
  }
  function stopCarry() {
    carryRef.current = null;
    setCarry(null);
  }
  function startNextWithSameDetails() {
    const c = lastDetailsRef.current;
    setSaved(null);
    if (!c) return;
    carryRef.current = c;
    setCarry(c);
    setMode("SCAN");
    setLastRawScan(null);
    setScanSegments(null);
    setMessage(null);
    const { token, ...fields } = c;
    setForm((f) => ({ ...f, ...fields, batchCode: "", barcode: "", partId: "", partNameFree: "" }));
    if (isSeatSliderZone) setCameraOpen("scan");
    else setTimeout(() => scanInputRef.current?.focus(), 0);
  }
  function resetForKeepGoing() {
    setForm((f) => ({
      ...f,
      batchCode: "",
      barcode: "",
      manualIdNote: "",
      partId: "",
      partNameFree: "",
      qty: "1",
      // back to the default for the next entry
      defectCategory: "",
      defectId: "",
      customDefectName: "",
      customDefectCategory: "G",
      reasonId: "",
      rejectionWhy: "",
      operator: "",
      isRepeatedProblem: false,
      rejectionPlanType: "UNPLANNED",
      // Unplanned by default (user, 2026-10-24)
      rejectionPlanRemark: ""
    }));
    setAutoFetched(false);
    setAutoFetchedNote("");
    clearPhoto();
    clearVoice();
    stopCarry();
    scanInputRef.current?.focus();
  }
  function clearPhoto() {
    setPhoto(null);
    setPhotoPreview((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return "";
    });
  }
  function onPhotoCaptured(f) {
    setPhoto(f);
    setPhotoPreview((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return URL.createObjectURL(f);
    });
  }
  function onMachineChange(value) {
    update("machineId", value);
  }
  function onCameraDetected(text) {
    setLastRawScan({ text: text.trim() });
    const code = toTBD(text.trim());
    setForm((f) => ({ ...f, batchCode: code }));
    setAutoFetched(false);
    setCameraOpen(null);
    handleScan(code);
  }
  async function handleScan(codeArg) {
    const raw = (codeArg ?? form.batchCode).trim();
    const code = toTBD(raw);
    if (!code || looking) return;
    if (!form.zoneId) {
      setMessage({ type: "err", text: "Select a zone first (Seat Slider, Recliner, or from the dropdown) before scanning." });
      return;
    }
    voiceRunRef.current += 1;
    setVoicePart(null);
    if (code !== raw) setForm((f) => ({ ...f, batchCode: code }));
    setLooking(true);
    setMessage(null);
    setMsgFromScan(true);
    setAutoFetchedNote("");
    setScanShiftHint("");
    setScanPartName(null);
    setScanPartCandidates(null);
    setScanSegments(null);
    try {
      const res = await rbFetch("/api/redbin/scan-lookup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ batchCode: code, zoneId: form.zoneId || void 0, allowRescan: rescanCodeRef.current === code })
      });
      const data = await res.json().catch(() => ({ error: `Server did not answer properly (${res.status}) \u2014 scan again in a moment.` }));
      if (!res.ok) {
        if (data.duplicate) {
          setDupScan(data.duplicate);
          return;
        }
        setMessage({ type: "err", text: data.error ?? "Scan lookup failed" });
        return;
      }
      const selZoneName = zones.find((z) => z.id === form.zoneId)?.name ?? "";
      const selIsRecliner = isReclinerZone(selZoneName);
      const selIsThin = isThinReclinerZone(selZoneName);
      const selIsSeatSlider = /seat slider/i.test(selZoneName);
      const selShort = selZoneName.replace(/^Zone\s*\d+\s*-\s*/, "").trim() || "this zone";
      const scheme = data.decoded ? data.scheme ?? "RECLINER" : null;
      const SCHEME_LABEL = {
        RECLINER: { code: "Recliner (TBD)", zone: "Recliner" },
        SEAT_SLIDER: { code: "Seat Slider", zone: "Seat Slider" },
        ROUND_RECLINER: { code: "Round Recliner", zone: "Thin Recliner" }
      };
      const refuse = () => {
        setForm((f) => ({ ...f, batchCode: "", partId: "", partNameFree: "" }));
        setAutoFetched(false);
      };
      const wrong = (sch) => {
        refuse();
        const l = SCHEME_LABEL[sch] ?? SCHEME_LABEL.RECLINER;
        setMessage({ type: "err", text: `This is a ${l.code} code \u2014 it cannot be registered in ${selShort}. Select the ${l.zone} zone for this part.` });
      };
      if (form.zoneId) {
        if (selIsRecliner && scheme !== "RECLINER") {
          if (scheme) wrong(scheme);
          else refuse(), setMessage({ type: "err", text: `This is not a Recliner bar code \u2014 it cannot be registered in ${selShort}. Scan a Recliner (TBD) part, or change the zone.` });
          return;
        }
        if (selIsSeatSlider && scheme && scheme !== "SEAT_SLIDER") {
          wrong(scheme);
          return;
        }
        if (selIsThin && scheme && scheme !== "ROUND_RECLINER") {
          wrong(scheme);
          return;
        }
        if (!selIsRecliner && !selIsSeatSlider && !selIsThin && scheme) {
          wrong(scheme);
          return;
        }
      }
      setScannedLine(
        data.line && data.line.active === false && data.line.zoneId ? { id: data.line.id, name: `${data.line.name} (inactive in Masters)`, zoneId: data.line.zoneId } : null
      );
      const cr = carryRef.current;
      const scanLineId = data.line?.id ?? cr?.productionLineId ?? "";
      setForm((f) => ({
        ...f,
        zoneId: data.zone?.id ?? f.zoneId,
        partId: data.part?.id ?? "",
        partNameFree: "",
        // Model is deliberately NOT taken from the scan — see the Model field.
        modelId: cr && scanLineId === cr.productionLineId ? cr.modelId : "",
        shiftId: data.shift?.id ?? cr?.shiftId ?? "",
        productionLineId: scanLineId,
        // A Round Recliner read comes back cleaned (gaps gone, the India 1 read as I) — store that form.
        ...data.scheme === "ROUND_RECLINER" && typeof data.batchCode === "string" ? { batchCode: data.batchCode } : {}
      }));
      if (data.scheme === "SEAT_SLIDER") {
        setScanShiftHint(data.shiftLabel ?? "");
        setAutoFetchedNote(data.message ?? "");
      }
      if (!data.decoded) {
        setAutoFetched(false);
        setAutoFetchedNote(data.message ?? "Could not auto-detect fields from this code \u2014 fill manually.");
        return;
      }
      if (!data.found) {
        setAutoFetched(false);
        setAutoFetchedNote("");
        setMessage({ type: "err", text: data.message ?? "Part not found for this bar code. Please verify the barcode or update the master data." });
        return;
      }
      setAutoFetched(true);
      setMessage(null);
      if (data.scheme === "SEAT_SLIDER") {
        const bits = [
          `part ${data.partCode}${data.part?.partName ? ` (${data.part.partName})` : ""}`,
          data.line?.name ?? null,
          data.shiftLabel ? `${data.shiftLabel} shift${data.shift?.name ? ` (${data.shift.name})` : ""}` : null,
          data.date ? `made ${data.date}` : "date unreadable",
          data.productionQty != null ? `line count ${data.productionQty}` : null,
          data.lockBarLot ? `lock bar lot ${data.lockBarLot}${data.lockBarDate ? ` of ${data.lockBarDate}` : ""}` : null
        ].filter(Boolean);
        const lineNote = data.line && data.line.active === false ? ` \u2014 ${data.line.name} is switched off in Masters \u2192 Production Lines; it has been selected anyway, please re-activate it.` : data.lineMissing ? ` \u2014 the rail says ${data.lineMissing}, which is not in the Seat Slider Production Lines master. Add it in Masters \u2192 Production Lines, or pick the line by hand.` : "";
        setAutoFetchedNote(`Code read: ${bits.join(" \xB7 ")}${lineNote}`);
      } else if (data.scheme === "RECLINER" || data.scheme === "ROUND_RECLINER") {
        setScanPartName(data.partName ?? null);
        setScanPartCandidates(data.partCandidates ?? null);
        setScanSegments(data.segments ?? null);
        setAutoFetchedNote(data.message ?? "");
      } else if (data.lineNeedsZone) {
        setAutoFetchedNote("Select the Zone to auto-fill the Production Line \u2014 the bar code doesn't carry the zone.");
      } else {
        setAutoFetchedNote("");
      }
    } catch {
      setMessage({ type: "err", text: "Could not reach the server \u2014 check the network and scan again." });
    } finally {
      setLooking(false);
    }
  }
  const [plannedConfirm, setPlannedConfirm] = useState(false);
  const [dupScan, setDupScan] = useState(null);
  const rescanCodeRef = useRef(null);
  function treatAsNewCode() {
    if (!dupScan) return;
    const code = dupScan.batchCode;
    rescanCodeRef.current = code;
    setDupScan(null);
    setMessage(null);
    setForm((f) => ({ ...f, batchCode: code }));
    handleScan(code);
  }
  function clearDuplicate() {
    setDupScan(null);
    setForm((f) => ({ ...f, batchCode: "", barcode: "" }));
    setAutoFetched(false);
    setMessage(null);
  }
  const [plannedTick, setPlannedTick] = useState(false);
  async function submit(e, plannedConfirmed = false) {
    e?.preventDefault();
    setMessage(null);
    setMsgFromScan(false);
    if (isPlanned && !plannedConfirmed) {
      if (!form.rejectionPlanRemark.trim()) {
        setMessage({ type: "err", text: "Remark is required for a planned rejection \u2014 say why it was planned." });
        return;
      }
      setPlannedTick(false);
      setPlannedConfirm(true);
      return;
    }
    setPlannedConfirm(false);
    if (!isPlanned && (!form.operator.trim() || !form.lineLeader.trim())) {
      setMessage({ type: "err", text: !form.operator.trim() ? "Select the Operator \u2014 it is mandatory." : "Select the Production Line Leader \u2014 it is mandatory." });
      return;
    }
    if (!isPlanned && !form.rejectionWhy.trim()) {
      setMessage({ type: "err", text: "Write Why? \u2014 explain why this defect happened. It is mandatory." });
      return;
    }
    if (!isPlanned && manualBlocked && !String(form.batchCode ?? "").trim()) {
      setMessage({ type: "err", text: "Scan the part's bar code first \u2014 at this station every rejection entry needs its bar code." });
      scanInputRef.current?.focus();
      return;
    }
    setSubmitting(true);
    try {
      if (isPlanned && !form.rejectionPlanRemark.trim()) {
        setMessage({ type: "err", text: "Remark is required for a planned rejection \u2014 say why it was planned." });
        return;
      }
      const res = await rbFetch("/api/redbin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...form, source: mode, allowRescan: !!form.batchCode && rescanCodeRef.current === form.batchCode, ...backDated ? { entryDate, entryTime } : {} })
      });
      const data = await res.json().catch(() => ({ error: `Server did not answer properly (${res.status}) \u2014 check Rejection History before saving again.` }));
      if (!res.ok) {
        if (data.duplicate) {
          setDupScan(data.duplicate);
          return;
        }
        setMessage({ type: "err", text: data.error ?? "Failed to save" });
        return;
      }
      let photoNote = "";
      if (photo && data.record?.id) {
        const fd = new FormData();
        fd.append("file", photo);
        fd.append("category", "Defect Photo");
        fd.append("redBinRecordId", data.record.id);
        const up = await rbFetch("/api/attachments", { method: "POST", body: fd }).catch(() => null);
        photoNote = up?.ok ? " Photo attached." : " (Photo upload failed \u2014 add it from the record page.)";
      }
      snapshotDetails(data.record.redBinNumber);
      setSaved({
        token: data.record.redBinNumber,
        note: [isPlanned && data.plannedNumber ? `Planned register no. ${data.plannedNumber}.` : "", photoNote.trim()].filter(Boolean).join(" "),
        planned: isPlanned || data.record.rejectionPlanType === "PLANNED",
        code: data.record.batchCode ?? data.record.barcode ?? null,
        id: data.record.id,
        ...plateInfo()
      });
      resetForKeepGoing();
    } catch {
      setMessage({ type: "err", text: "Could not reach the server \u2014 check Rejection History before saving again, the entry may already be saved." });
    } finally {
      setSubmitting(false);
    }
  }
  const isGearLifter = /gear\s*lifter/i.test(zones.find((z) => z.id === form.zoneId)?.name ?? "");
  const allLines = scannedLine && !lines.some((l) => l.id === scannedLine.id) ? [...lines, scannedLine] : lines;
  const filteredLines = allLines.filter((l) => !form.zoneId || l.zoneId === form.zoneId).filter((l) => !isGearLifter || /^line[-\s]?0*1$/i.test(l.name.trim()));
  useEffect(() => {
    if (!isGearLifter) return;
    if (form.modelId) update("modelId", "");
    if (!form.productionLineId && filteredLines.length === 1) update("productionLineId", filteredLines[0].id);
  }, [isGearLifter]);
  const THIN_RECLINER_STATIONS = /* @__PURE__ */ new Set([...Array.from({ length: 18 }, (_, i) => `ST#${i + 1}`), "IFM Station"]);
  const thinStep = (name) => {
    const m = /^ST#(\d+)$/i.exec(name.trim());
    return m ? Number(m[1]) : 999;
  };
  const selLineName = lines.find((l) => l.id === form.productionLineId)?.name ?? "";
  const isThinLine = (lineName) => /thin\s*recliner/i.test(lineName) || isThinReclinerZone(zones.find((z) => z.id === form.zoneId)?.name);
  const stageOf = (name) => {
    const st = /^\s*st\s*#\s*(\d+)\s*$/i.exec(name);
    if (st) return Number(st[1]);
    if (/^\s*blank\b/i.test(name)) return 0;
    if (/^\s*final\s*$/i.test(name)) return 1e3;
    const m = /\((\d+)\s*(?:st|nd|rd|th)\)/i.exec(name);
    return m ? Number(m[1]) : null;
  };
  const stNorm = (x) => x.replace(/\s+/g, " ").trim().toLowerCase();
  const selZoneNameForLine = zones.find((z) => z.id === form.zoneId)?.name ?? "";
  const lineWiseZone = zoneKey(selZoneNameForLine) === "sub assy";
  const [lineStations, setLineStations] = useState(null);
  useEffect(() => {
    if (!lineWiseZone || !selLineName) {
      setLineStations(null);
      return;
    }
    let cancelled = false;
    rbFetch(`/api/station-parts?${new URLSearchParams({ zone: selZoneNameForLine, line: selLineName })}`).then((r) => r.ok ? r.json() : null).then((d) => {
      if (cancelled) return;
      if (!d || d.lineFellBack) {
        setLineStations(null);
        return;
      }
      setLineStations({
        line: selLineName,
        on: new Set((d.stations ?? []).map((x) => stNorm(x.process))),
        all: new Set((d.processes ?? []).map((x) => stNorm(x)))
      });
    }).catch(() => {
      if (!cancelled) setLineStations(null);
    });
    return () => {
      cancelled = true;
    };
  }, [lineWiseZone, selZoneNameForLine, selLineName]);
  function machinesForLine(lineName) {
    const thin = isThinLine(lineName);
    const ls = lineStations && lineStations.line === lineName && lineStations.on.size ? lineStations : null;
    const machinesInZone = machines.filter((m) => {
      if (m.zoneId && form.zoneId && m.zoneId !== form.zoneId) return false;
      if (ls && ls.all.has(stNorm(m.name)) && !ls.on.has(stNorm(m.name))) return false;
      return thin ? THIN_RECLINER_STATIONS.has(m.name) : !THIN_RECLINER_STATIONS.has(m.name);
    });
    return machinesInZone.some((m) => stageOf(m.name) != null) ? machinesInZone.map((m, i) => ({ m, key: stageOf(m.name) ?? 2e3 + i })).sort((a, b) => a.key - b.key).map((x) => x.m) : thin ? [...machinesInZone].sort((a, b) => thinStep(a.name) - thinStep(b.name)) : machinesInZone;
  }
  const filteredMachines = machinesForLine(selLineName);
  useEffect(() => {
    if (lineStations && form.machineId && !filteredMachines.some((m) => m.id === form.machineId)) setForm((f) => ({ ...f, machineId: "" }));
  }, [lineStations]);
  const [stationDefects, setStationDefects] = useState([]);
  const [stationPartNames, setStationPartNames] = useState([]);
  const [defectQuery, setDefectQuery] = useState("");
  const [defectListUp, setDefectListUp] = useState(false);
  const machineNameSel = machines.find((m) => m.id === form.machineId)?.name ?? "";
  const zoneNameSel = zones.find((z) => z.id === form.zoneId)?.name ?? "";
  const lineNameSel = lines.find((l) => l.id === form.productionLineId)?.name ?? "";
  useEffect(() => {
    if (!zoneNameSel) {
      setStationDefects([]);
      setStationPartNames([]);
      return;
    }
    let cancelled = false;
    fetchStationLists(zoneNameSel, machineNameSel, lineNameSel).then((d) => {
      if (cancelled) return;
      setStationDefects(d.defects);
      setStationPartNames(d.partNames);
      const offered = new Set(defectOptionsFor(d.defects).options.map((x) => x.id));
      setForm((f) => {
        if (!f.defectId || f.defectId === "__OTHERS__" || offered.has(f.defectId)) return f;
        return {
          ...f,
          defectId: "",
          defectCategory: "",
          rejectionWhy: f.rejectionWhy === lastSuggestedWhy.current ? "" : f.rejectionWhy,
          reasonId: f.reasonId === powerCutReasonId ? "" : f.reasonId
        };
      });
    }).catch(() => {
      if (!cancelled) {
        setStationDefects([]);
        setStationPartNames([]);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [zoneNameSel, machineNameSel, lineNameSel]);
  const selectedZoneLabel = zones.find((z) => z.id === form.zoneId)?.name.replace(/^Zone\s*\d+\s*-\s*/, "").trim();
  const defectGroup = defectGroupOf(selectedZoneLabel);
  const zoneFilteredDefects = defects.filter((d) => !d.zoneName || !defectGroup || d.zoneName === defectGroup);
  const [fallen, setFallen] = useState(false);
  const fallenDefectId = zoneFilteredDefects.find((d) => /fallen\s*down/i.test(d.name))?.id ?? "";
  useEffect(() => {
    if (fallen && fallenDefectId) setForm((f) => f.defectId === fallenDefectId ? f : { ...f, defectId: fallenDefectId });
  }, [fallen, fallenDefectId, form.machineId]);
  useEffect(() => {
    setFallen(false);
  }, [form.zoneId]);
  const normDefect = (n) => n.replace(/\s+/g, " ").trim().toLowerCase();
  const defectOptionsFor = (stationList) => {
    const names = new Set(stationList.map(normDefect));
    const scoped = names.size ? zoneFilteredDefects.filter((d) => d.category === "A" || names.has(normDefect(d.name))) : [];
    return { options: scoped.length ? scoped : zoneFilteredDefects, scoped: scoped.length > 0 };
  };
  const { options: defectOptions, scoped: defectsAreStationScoped } = defectOptionsFor(stationDefects);
  const stationDefectIds = new Set(defectOptions.map((d) => d.id));
  const defectSearch = (typed) => {
    const q = typed.trim();
    const here = q ? similarDefects(q, defectOptions, 12) : [];
    const master = q ? similarDefects(q, zoneFilteredDefects.filter((d) => !stationDefectIds.has(d.id)), 6) : [];
    const same = q ? zoneFilteredDefects.find((d) => defectKey(d.name) === defectKey(q)) : void 0;
    return { here, master, same };
  };
  const pickMasterDefect = (d) => {
    if (stationDefectIds.has(d.id)) {
      onDefectChange(d.id);
      return;
    }
    onDefectChange("__OTHERS__");
    setForm((f) => ({ ...f, customDefectName: d.name.trim(), customDefectCategory: ["A", "F", "G"].includes(d.category) ? d.category : "G" }));
  };
  const selectedDefect = defects.find((d) => d.id === form.defectId);
  const partLabel = parts.find((p) => p.id === form.partId);
  const erpMap = useErpMap();
  const optText = (o) => {
    const p = o.free ? null : parts.find((x) => x.id === o.value);
    return erpText(erpMap, o.name, p?.partCode);
  };
  const modelLabel = models.find((m) => m.id === form.modelId) ?? (addedModel && addedModel.id === form.modelId ? addedModel : void 0);
  const shiftLabel = shifts.find((s) => s.id === form.shiftId);
  const shiftsForZone = form.zoneId ? shifts.filter((s) => !s.zoneId || s.zoneId === form.zoneId) : shifts;
  const lineLabel = lines.find((l) => l.id === form.productionLineId);
  const showAutoFields = mode === "SCAN" && autoFetched;
  const zoneModelIds = form.zoneId ? zoneModelMap[form.zoneId] ?? [] : null;
  const zoneModels = zoneModelIds ? models.filter((m) => zoneModelIds.includes(m.id)) : models;
  const allowedModelNamesFor = (lineName) => selectedZoneLabel && lineName ? lineModelMap[selectedZoneLabel]?.[lineName] : void 0;
  const modelsForLineName = (lineName) => {
    const allowed = allowedModelNamesFor(lineName);
    return allowed && allowed.length ? zoneModels.filter((m) => allowed.includes(m.name)) : zoneModels;
  };
  const allowedModelNames = allowedModelNamesFor(lineLabel?.name);
  const modelsForLine = modelsForLineName(lineLabel?.name);
  useEffect(() => {
    if (!form.zoneId) return;
    const allowedIds = modelsForLine.map((m) => m.id);
    if (allowedModelNames && allowedModelNames.length === 1 && allowedIds.length === 1) {
      if (form.modelId !== allowedIds[0]) update("modelId", allowedIds[0]);
      return;
    }
    if (form.modelId && !autoFetched && !allowedIds.includes(form.modelId)) update("modelId", "");
  }, [form.zoneId, form.productionLineId]);
  const selectedModelName = modelLabel?.name;
  const isModelFilteredZone = !!(selectedZoneLabel && lineModelMap[selectedZoneLabel]);
  const ssLineTypeFor = (lineName) => selectedZoneLabel === "Seat Slider" ? SS_LINE_PART_TYPE[lineName ?? ""] : void 0;
  const ssLineType = ssLineTypeFor(lineLabel?.name);
  const partsForSelectionFor = (modelName, lineName) => {
    let list = parts;
    if (isModelFilteredZone && modelName) {
      const re = new RegExp(`\\b${modelName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`);
      const byModel = parts.filter((p) => p.models && re.test(p.models));
      if (byModel.length) list = byModel;
    }
    const lineType = ssLineTypeFor(lineName);
    if (lineType === "6W") {
      const f = list.filter((p) => !/\b4\s*way\b/i.test(p.partName));
      if (f.length) list = f;
    } else if (lineType === "4W") {
      const f = list.filter((p) => !/\b6\s*way\b/i.test(p.partName));
      if (f.length) list = f;
    }
    return list;
  };
  const partsForSelection = partsForSelectionFor(selectedModelName, lineLabel?.name);
  const stationPartOptions = useMemo(
    () => buildStationPartOptions(stationPartNames, parts, zoneNameSel, machineNameSel),
    [stationPartNames, parts, zoneNameSel, machineNameSel]
  );
  const useStationParts = stationPartOptions.length > 0;
  useEffect(() => {
    if (autoFetched || !useStationParts) return;
    const current = form.partId || (form.partNameFree ? `free:${form.partNameFree}` : "");
    if (current && !stationPartOptions.some((o) => o.value === current)) {
      setForm((f) => ({ ...f, partId: "", partNameFree: "" }));
    }
  }, [stationPartOptions, useStationParts, autoFetched]);
  const partSelectValue = form.partId || (form.partNameFree ? `free:${form.partNameFree}` : "");
  function onPartChange(value) {
    if (value.startsWith("free:")) {
      setForm((f) => ({ ...f, partId: "", partNameFree: value.slice(5) }));
    } else {
      setForm((f) => ({ ...f, partId: value, partNameFree: "" }));
    }
  }
  useEffect(() => {
    if (!scanPartName || !stationPartOptions.length) return;
    const opt = stationPartOptions.find((o) => o.name === scanPartName);
    if (!opt) return;
    onPartChange(opt.value);
    setScanPartName(null);
  }, [scanPartName, stationPartOptions]);
  useEffect(() => {
    if (!voicePart) return;
    if (Date.now() - voicePart.at > 15e3) {
      setVoicePart(null);
      return;
    }
    if (mode === "SCAN" && autoFetched && (form.partId || form.partNameFree || scanPartName)) {
      setVoicePart(null);
      return;
    }
    const inList = useStationParts ? stationPartOptions.some((o) => o.value === voicePart.value) : partsForSelection.some((p) => p.id === voicePart.value);
    if (!inList) return;
    onPartChange(voicePart.value);
    setVoicePart(null);
  }, [voicePart, stationPartOptions, useStationParts, mode, autoFetched, form.partId, form.partNameFree, scanPartName]);
  useEffect(() => {
    if (autoFetched) return;
    if (useStationParts) return;
    if (isModelFilteredZone && selectedModelName || ssLineType) {
      if (form.partId && !partsForSelection.some((p) => p.id === form.partId)) {
        const stale = form.partId;
        setForm((f) => f.partId === stale ? { ...f, partId: "" } : f);
      }
    }
  }, [form.modelId, form.zoneId, form.productionLineId]);
  const zoneShort = (name) => name.replace(/^Zone\s*\d+\s*-\s*/, "").trim();
  const zoneCode = (name) => {
    const n = /^Zone\s*(\d+)/i.exec(name)?.[1];
    return n ? `Z${n}` : "";
  };
  const seatSliderZone = zones.find((z) => /seat\s*slider/i.test(z.name));
  const reclinerZone = zones.find((z) => isReclinerZone(z.name));
  const isSeatSliderZone = !!seatSliderZone && form.zoneId === seatSliderZone.id;
  const twoUa = isTwoUaLine(lineNameSel);
  const manualBlocked = scanOnlyAt(zoneNameSel, machineNameSel, lineNameSel) && entryDate >= SCAN_ONLY_FROM;
  useEffect(() => {
    if (manualBlocked && mode === "MANUAL") setMode("SCAN");
  }, [manualBlocked, mode]);
  const qtyLocked = !twoUa && (!!(String(form.batchCode ?? "").trim() || String(form.barcode ?? "").trim()) || manualBlocked && !/power\s*cut/i.test(selectedDefect?.name ?? ""));
  useEffect(() => {
    if (qtyLocked && form.qty !== "1") setForm((f) => ({ ...f, qty: "1" }));
  }, [qtyLocked, form.qty]);
  function selectZone(zoneId) {
    onZoneChange(zoneId);
    setForm((f) => ({ ...f, batchCode: "", barcode: "", partId: "", partNameFree: "", modelId: "", shiftId: "" }));
    setAutoFetched(false);
    setAutoFetchedNote("");
    setScanPartName(null);
    setScanPartCandidates(null);
    setScanSegments(null);
    setMessage(null);
    clearVoice();
  }
  const voiceValueOf = (key) => ({
    line: form.productionLineId,
    station: form.machineId,
    model: form.modelId,
    shift: form.shiftId,
    qty: form.qty,
    plan: form.rejectionPlanType,
    part: partSelectValue,
    defect: form.defectId,
    reason: form.reasonId,
    operator: form.operator,
    leader: form.lineLeader,
    why: form.rejectionWhy,
    remark: form.rejectionPlanRemark
  })[key] ?? "";
  const voiceMark = (key) => voiceWaiting === key ? "wait" : voiceMarks[key] !== void 0 && voiceMarks[key] === voiceValueOf(key) ? VOICE_FREE_BOXES.some((b) => b.key === key) ? "spoken" : "voice" : voiceMiss.includes(key) && !voiceValueOf(key) ? "miss" : void 0;
  async function applyVoice(alternatives) {
    if (!form.zoneId) return null;
    const runAtStart = voiceRunRef.current;
    const scanLock = mode === "SCAN" && autoFetched;
    const lockedLine = scanLock && !!form.productionLineId;
    const lockedPart = scanLock && !!(form.partId || form.partNameFree);
    const lockedShift = scanLock && !!form.shiftId;
    const opt = (xs) => xs.map((x) => ({ value: x.id, label: x.name }));
    const boxesFor = (lineName, partOptions, defectOptions2) => [
      { key: "line", label: VOICE_BOX.line, aliases: VOICE_ALIASES.line, options: opt(filteredLines) },
      { key: "station", label: VOICE_BOX.station, aliases: VOICE_ALIASES.station, options: opt(machinesForLine(lineName)) },
      isGearLifter ? { key: "model", label: "Model (not used in Gear Lifter)", aliases: VOICE_ALIASES.model, textOnly: true } : { key: "model", label: VOICE_BOX.model, aliases: VOICE_ALIASES.model, options: opt(modelsForLineName(lineName)) },
      { key: "part", label: VOICE_BOX.part, aliases: VOICE_ALIASES.part, options: partOptions },
      { key: "shift", label: VOICE_BOX.shift, aliases: VOICE_ALIASES.shift, options: opt(shiftsForZone) },
      { key: "qty", label: VOICE_BOX.qty, aliases: VOICE_ALIASES.qty, number: true },
      { key: "plan", label: VOICE_BOX.plan, aliases: VOICE_ALIASES.plan, options: [{ value: "PLANNED", label: "Planned" }, { value: "UNPLANNED", label: "Unplanned" }] },
      { key: "defect", label: VOICE_BOX.defect, aliases: VOICE_ALIASES.defect, options: defectOptions2 },
      // "Power Cut" is never a reason by itself — it comes with the Power Cut defect.
      { key: "reason", label: VOICE_BOX.reason, aliases: VOICE_ALIASES.reason, options: opt(reasons.filter((r) => r.id !== powerCutReasonId)) },
      ...VOICE_FREE_BOXES.map((b) => ({ ...b, label: VOICE_BOX[b.key] })),
      ...VOICE_TEXT_BOXES.map((t) => ({ ...t, textOnly: true }))
    ];
    const lineNameOf = (id) => allLines.find((l) => l.id === id)?.name ?? "";
    const firsts = alternatives.map((text) => {
      const said = speech(text);
      const words = said.words;
      let lineName = lineNameOf(form.productionLineId);
      let parsed2 = parseByBoxName(words, boxesFor(lineName, [], []), voicePendingRef.current, said);
      const heardLine = parsed2.hits.filter((h) => h.key === "line").pop();
      if (heardLine && !lockedLine && lineNameOf(heardLine.value) !== lineName) {
        lineName = lineNameOf(heardLine.value);
        parsed2 = parseByBoxName(words, boxesFor(lineName, [], []), voicePendingRef.current, said);
      }
      return { text, words, said, parsed: parsed2, lineName };
    });
    const score = (x) => x.parsed.hits.filter((h) => !VOICE_FREE_BOXES.some((b) => b.key === h.key)).reduce((n, h) => n + (h.guess ? 1 : 2), 0) + x.parsed.misses.length;
    const run = firsts.reduce((best, x) => score(x) > score(best) ? x : best, firsts[0]);
    const last = (k) => run.parsed.hits.filter((h) => h.key === k).pop();
    const lineId = last("line") && !lockedLine ? last("line").value : form.productionLineId;
    let parsed = run.parsed;
    const wantsLists = [...parsed.named, parsed.pending].some((k) => k === "part" || k === "defect");
    const stationId = last("station")?.value ?? form.machineId;
    if (wantsLists) {
      const name = machines.find((m) => m.id === stationId)?.name ?? "";
      const modelName = models.find((m) => m.id === (last("model")?.value ?? form.modelId))?.name;
      const lists = await fetchStationLists(zoneNameSel, name, run.lineName).catch(() => ({ defects: [], partNames: [] }));
      const partOptions = lists.partNames.length ? buildStationPartOptions(lists.partNames, parts, zoneNameSel, name).map((o) => ({ value: o.value, label: o.label })) : partsForSelectionFor(modelName, run.lineName).map((p) => ({ value: p.id, label: `${p.partName} (${p.partCode})` }));
      const defectOptions2 = defectOptionsFor(lists.defects).options.map((d) => ({ value: d.id, label: d.name.trim() }));
      parsed = parseByBoxName(run.words, boxesFor(run.lineName, partOptions, defectOptions2), voicePendingRef.current, run.said);
    }
    if (voiceRunRef.current !== runAtStart) return null;
    voicePendingRef.current = parsed.pending;
    setVoiceWaiting(parsed.pending);
    const filled = /* @__PURE__ */ new Map();
    const kept = [];
    const notUsed = [];
    const marks = {};
    const next = {};
    const heardDefect = parsed.hits.filter((h) => h.key === "defect").pop()?.value ?? "";
    const defectIsPowerCut = isPowerCut(defects.find((d) => d.id === (heardDefect || form.defectId))?.name);
    let defectId = "", reasonId = "", partValue = "";
    for (const h of parsed.hits) {
      const box = VOICE_BOX[h.key] ?? h.key;
      const locked = h.key === "line" && lockedLine || h.key === "part" && lockedPart || h.key === "shift" && lockedShift;
      if (locked) {
        kept.push({ box, value: h.key === "line" ? lineLabel?.name ?? "" : h.key === "shift" ? shiftLabel?.name ?? "" : partLabel?.partName ?? form.partNameFree });
        continue;
      }
      if (h.key === "reason" && defectIsPowerCut) {
        notUsed.push(`${box} (Power Cut sets it)`);
        continue;
      }
      filled.set(box, { value: h.label, guess: h.guess });
      if (h.key === "line") next.productionLineId = h.value;
      else if (h.key === "station") next.machineId = h.value;
      else if (h.key === "model") next.modelId = h.value;
      else if (h.key === "shift") next.shiftId = h.value;
      else if (h.key === "qty") next.qty = qtyLocked ? "1" : h.value;
      else if (h.key === "plan") next.rejectionPlanType = h.value;
      else if (h.key === "defect") defectId = h.value;
      else if (h.key === "reason") reasonId = h.value;
      else if (h.key === "part") partValue = h.value;
      else if (h.key === "operator") next.operator = h.value;
      else if (h.key === "leader") next.lineLeader = h.value;
      else if (h.key === "why") next.rejectionWhy = h.value;
      else if (h.key === "remark") next.rejectionPlanRemark = h.value;
      marks[h.key] = h.value;
    }
    setForm((f) => {
      const n = { ...next };
      if (scanLockRef.current && f.productionLineId) delete n.productionLineId;
      if (scanLockRef.current && f.shiftId) delete n.shiftId;
      return { ...f, ...n };
    });
    if (partValue) setVoicePart({ value: partValue, at: Date.now() });
    if (defectId) void onDefectChange(defectId);
    if (reasonId) setForm((f) => isPowerCut(defects.find((d) => d.id === f.defectId)?.name) ? f : { ...f, reasonId });
    setVoiceMarks((m) => ({ ...m, ...marks }));
    setVoiceMiss((m) => [.../* @__PURE__ */ new Set([...m.filter((k) => !(k in marks)), ...parsed.misses.map((x) => x.key)])]);
    return {
      heard: run.text,
      filled: [...filled].map(([box, v]) => ({ box, value: v.value, ...v.guess ? { guess: true } : {} })),
      kept,
      notInList: parsed.misses.map((x) => ({ box: x.label, heard: x.heard, near: x.near })),
      typeByHand: [...parsed.textOnly, ...notUsed],
      waiting: parsed.pending ? VOICE_BOX[parsed.pending] ?? parsed.pending : null,
      ignored: parsed.ignored
    };
  }
  const stationField = <>
      <Field label="Machine / Station" required mark={voiceMark("station")}>
        <select className="input" value={form.machineId} onChange={(e) => onMachineChange(e.target.value)} required>
          <option value="">Select Station</option>
          {filteredMachines.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
        </select>
      </Field>
    </>;
  const modelField = <>
      <Field label="Model" mark={voiceMark("model")}>
        {
    /* Optional and never auto-filled: one part code serves many models and the 2D code carries
       no model field, so anything filled here would be a guess. The line leader picks it. */
  }
        <select
    className="input disabled:bg-slate-100 disabled:text-slate-400"
    value={form.modelId}
    onChange={(e) => update("modelId", e.target.value)}
    disabled={isGearLifter}
  >
          <option value="">{isGearLifter ? "N/A" : "Select Model (optional)"}</option>
          {modelsForLine.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
          {
    /* A scanned model outside the zone's list stays visible rather than silently blank. */
  }
          {modelLabel && !modelsForLine.some((m) => m.id === modelLabel.id) && <option value={modelLabel.id}>{modelLabel.name}</option>}
          {addedModel && addedModel.id !== modelLabel?.id && !modelsForLine.some((m) => m.id === addedModel.id) && <option value={addedModel.id}>{addedModel.name}</option>}
        </select>
        {
    /* "+ Add model" (user, 1-Dec-2026: "user agar model na ho khud add kre"): saved to the Model master and tied to
       this zone (and line, where lines carry their own list), then selected. */
  }
        {!isGearLifter && (newModel === null ? <button
    type="button"
    disabled={!form.zoneId}
    onClick={() => {
      setNewModel("");
      setModelErr("");
    }}
    className="mt-1 text-[12.5px] font-bold text-indigo-700 hover:underline disabled:text-slate-400 disabled:no-underline"
  >
              + Add model{form.zoneId ? "" : " (pick the zone first)"}
            </button> : <div className="mt-1 flex items-center gap-1.5">
              <input
    className="input !py-1 flex-1 min-w-0"
    autoFocus
    placeholder="New model, e.g. YXA"
    value={newModel}
    onChange={(e) => setNewModel(e.target.value)}
    onKeyDown={(e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        void addModel();
      }
      if (e.key === "Escape") setNewModel(null);
    }}
  />
              <button
    type="button"
    onClick={() => void addModel()}
    disabled={!newModel.trim() || modelSaving}
    className="rounded-lg bg-indigo-600 text-white text-[12.5px] font-bold px-2.5 py-1.5 disabled:opacity-50"
  >{modelSaving ? "Adding\u2026" : "Add"}</button>
              <button type="button" onClick={() => setNewModel(null)} className="text-[12.5px] font-semibold text-slate-500 px-1">Cancel</button>
            </div>)}
        {modelErr && <p className="mt-0.5 text-[12px] text-red-600">{modelErr}</p>}
      </Field>
    </>;
  return <div ref={rootRef} className="w-full max-w-none h-full overflow-auto">
    <div ref={contentRef} style={zoom < 1 ? { zoom } : void 0} className="flex flex-col">
      <div className="relative text-center mb-2 shrink-0">
        {
    /* Entry date — top-left corner (the Back button holds the right). */
  }
        <div className={`absolute left-0 top-0 flex items-center gap-1.5 rounded-lg border px-2 py-1 text-xs ${backDated ? "border-amber-400 bg-amber-50 text-amber-900" : "border-slate-200 bg-white text-slate-600"}`}>
          <label htmlFor="entry-date" className="font-semibold">{backDated ? "Back date" : "Date"}</label>
          <DateInput
    id="entry-date"
    type="date"
    value={entryDate}
    min={istDaysAgo(BACK_DATE_DAYS)}
    max={istToday()}
    onChange={(e) => {
      const v = e.target.value || istToday();
      const min = istDaysAgo(BACK_DATE_DAYS);
      setEntryDate(v > istToday() ? istToday() : v < min ? min : v);
    }}
    className="rounded border border-slate-300 bg-white px-1 py-0.5 text-xs"
  />
          {backDated && <>
              <label htmlFor="entry-time" className="font-semibold">Time <span className="font-normal opacity-70">(optional)</span></label>
              <input
    id="entry-time"
    type="time"
    value={entryTime}
    onChange={(e) => setEntryTime(e.target.value)}
    className="rounded border border-slate-300 bg-white px-1 py-0.5 text-xs"
  />
              <button
    type="button"
    title="Back to today"
    onClick={() => {
      setEntryDate(istToday());
      setEntryTime("");
    }}
    className="rounded px-1 font-bold text-amber-800 hover:bg-amber-100"
  >✕</button>
            </>}
        </div>
        <h1 className="text-xl font-bold text-slate-800">Rejection Entry</h1>
        <p className="text-slate-400 text-xs">Record an NG part into the Red Bin traceability system.</p>
      </div>

      {
    /* Zone-first selector — pick the zone before scanning or manual entry. It sets the same
       form.zoneId the rest of the page already keys off, so every downstream field stays scoped. */
  }
      <div className="mb-2.5 shrink-0 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5">
        {
    /* The label sits ABOVE the tiles rather than beside them. Inline, it ate 110px of the row,
       which was the difference between six tiles on one line and six tiles on two — and a zone
       selector that wraps hides half the zones below the fold on the line tablet. */
  }
        <div className="text-center text-xs font-semibold text-slate-600 mb-1.5">
          Select Zone <span className="text-red-500">*</span>
        </div>
        {
    /* Every zone is its own tile (user 2026-09-26): the four quieter zones used to hide inside
                a "More zones…" dropdown, which took two taps and hid where the entry was going. The tile
                carries the zone code the shop floor already uses (Z1…Z6).
    
                One line on every screen: the six share the width equally (flex-1 + min-w-0) instead of
                each demanding 118px and wrapping when they cannot all have it. */
  }
        <div className="flex items-stretch justify-center gap-1.5">
          {zones.map((z) => {
    const on = form.zoneId === z.id;
    return <button
      key={z.id}
      type="button"
      onClick={() => selectZone(z.id)}
      title={zoneShort(z.name)}
      className={`flex-1 min-w-0 basis-0 px-1.5 py-1.5 rounded-xl border text-center transition ${on ? "bg-red-600 border-red-600 shadow" : "bg-white border-slate-300 hover:border-red-300"}`}
    >
                {
      /* The zone's own part, where there is one: on the line people pick the tile by the
         picture before they read the name. */
    }
                <ZoneGlyph zoneName={z.name} size={22} fill rounded={4} className="mb-1" />
                <span className={`block text-[10.5px] font-bold tracking-wider ${on ? "text-red-200" : "text-slate-400"}`}>{zoneCode(z.name)}</span>
                {
      /* Wraps onto a second line rather than being cut. With seven tiles sharing a
         tablet's width, "Sub Assembly" and "Thin Recliner" no longer fit on one line, and
         a name ending in "…" is the one thing this screen must not show. The row
         stretches every tile to the tallest, so they stay the same height. */
    }
                <span className={`block text-[13px] font-bold leading-tight break-words ${on ? "text-white" : "text-slate-800"}`}>{zoneShort(z.name)}</span>
              </button>;
  })}
        </div>
        {form.zoneId ? <p className="text-center text-[13px] text-slate-500 mt-1.5">
            Working in <b className="text-slate-700">{zoneShort(zones.find((z) => z.id === form.zoneId)?.name ?? "")}</b>
            {isSeatSliderZone ? " \u2014 scan the 2D code on the rail (DataMatrix)." : reclinerZone && form.zoneId === reclinerZone.id ? " \u2014 camera scans the bar code." : "."}
            {" "}Only {zoneShort(zones.find((z) => z.id === form.zoneId)?.name ?? "")} parts can be entered here.
          </p> : <p className="text-center text-[13px] text-amber-600 mt-1.5">Select a zone to begin scanning or manual entry.</p>}
        {
    /* Power Cut entry (user, 12-Nov-2026 Sub Assembly; 13-Nov-2026 every zone): all lines, all stations, one save.
       Child Part Rejection beside it (user, 9-Dec-2026). */
  }
        {!!form.zoneId && <div className="mt-2 text-center">
            {RB_EXTRA_LINKS && <a href={`/rejection-entry/power-cut?zone=${encodeURIComponent(form.zoneId)}`} className="inline-block rounded-xl bg-gradient-to-b from-amber-500 to-amber-600 px-6 py-2 text-white shadow-md hover:from-amber-600 hover:to-amber-700">
              <span className="block text-[16px] font-extrabold">⚡ Power Cut entry</span>
              <span className="block text-[11.5px] font-semibold opacity-90">all lines · all stations · one save</span>
            </a>}
            <button
    type="button"
    onClick={() => setFallen((v) => !v)}
    aria-pressed={fallen}
    className={`ml-3 inline-block rounded-xl px-6 py-2 align-top shadow-md ${fallen ? "bg-violet-700 text-white ring-4 ring-violet-300" : "bg-gradient-to-b from-violet-500 to-violet-600 text-white hover:from-violet-600 hover:to-violet-700"}`}
  >
              <span className="block text-[16px] font-extrabold">⬇ Fallen Down Parts</span>
              <span className="block text-[11.5px] font-semibold opacity-90">{fallen ? "ON \xB7 tap again to turn off" : "fell on the line \xB7 inspection"}</span>
            </button>
            {
    /* Child Part Rejection (user, 9-Dec-2026): a child part rejected on the line — every zone. */
  }
            {RB_EXTRA_LINKS && <a
    href={`/rejection-entry/child-part?zone=${encodeURIComponent(form.zoneId)}`}
    className="ml-3 inline-block rounded-xl bg-gradient-to-b from-teal-600 to-teal-700 px-6 py-2 align-top text-white shadow-md hover:from-teal-700 hover:to-teal-800"
  >
              <span className="block text-[16px] font-extrabold">🔩 Child Part Rejection</span>
              <span className="block text-[11.5px] font-semibold opacity-90">ERP name · code · qty · supplier</span>
            </a>}
            {fallen && <p className="mx-auto mt-2 max-w-xl rounded-lg border border-violet-300 bg-violet-50 px-3 py-1.5 text-[13px] font-semibold text-violet-800">
                Fallen Down Parts entry — defect is set to Fallen Down Parts. These entries go to the Red Bin for inspection and are not counted in Rejection PPM or scrap cost (COPQ).
                {!fallenDefectId && <span className="block text-red-700">The defect is being added to this zone — reload the page in a minute if it is not picked yet.</span>}
              </p>}
          </div>}
      </div>

      {
    /* Two columns (sample L3, user 2026-10-16). LEFT — Scan / Manual and the boxes the bar code
       fills by itself (Zone, Production Line, Part, Shift), then the photo. RIGHT — what the line
       leader fills, by hand or by voice, and Save. Below lg the right column follows the left.
       The tabs are buttons inside the form now, so they are type="button" (a plain button would
       submit it). */
  }
      <form onSubmit={submit} className={`rej-form grid gap-3 lg:grid-cols-[minmax(300px,34%)_minmax(0,1fr)] items-start ${form.zoneId ? "" : "pointer-events-none opacity-50 select-none"}`}>
        {
    /* Every box that has a value turns green, so the line leader sees what is still empty (user, 2026-10-24). */
  }
        <style>{`
          .rej-form input.input:not(:placeholder-shown):not([type=file]), .rej-form textarea.input:not(:placeholder-shown),
          .rej-form select.input:has(option:checked:not([value=""])) { border-color: #16a34a !important; background-color: #f0fdf4 !important; }
        `}</style>
        <div className="min-w-0">
        <div className="flex gap-1.5 shrink-0">
          <button
    type="button"
    onClick={() => setMode("SCAN")}
    className={`px-4 py-1.5 text-sm font-semibold rounded-t-md ${mode === "SCAN" ? "bg-sky-50 border border-b-0 border-sky-200 text-red-600 shadow-sm" : "bg-slate-100 text-slate-500 hover:bg-slate-200"}`}
  >
            Scan (Bar Code)
          </button>
          <button
    type="button"
    onClick={() => {
      if (!manualBlocked) setMode("MANUAL");
    }}
    disabled={manualBlocked}
    title={manualBlocked ? "The part at this station carries its bar code \u2014 scan it; manual entry is not allowed" : void 0}
    className={`px-4 py-1.5 text-sm font-semibold rounded-t-md ${manualBlocked ? "bg-slate-100 text-slate-400 opacity-40 blur-[0.5px] cursor-not-allowed" : mode === "MANUAL" ? "bg-white border border-b-0 border-slate-200 text-red-600 shadow-sm" : "bg-slate-100 text-slate-500 hover:bg-slate-200"}`}
  >
            Manual Entry
          </button>
        </div>
          <div className={`border rounded-b-lg rounded-tr-lg shadow-sm p-3 space-y-2.5 ${mode === "SCAN" ? "bg-sky-50/60 border-sky-200" : "bg-white border-slate-200"}`}>
        {mode === "SCAN" && <section>
            <label className="block text-xs font-semibold text-slate-700 mb-1">
              {isSeatSliderZone ? "Code (scan it with the camera below, or type it) \u2014 Part, Model, Shift & Line auto-fill where available" : "Scan Bar Code (hand scanner input) \u2014 Part, Model, Shift & Line auto-fill on scan"}
            </label>
            <input
    ref={scanInputRef}
    autoFocus
    className="w-full border-2 border-red-300 focus:border-red-500 focus:outline-none rounded-lg px-3 py-2 text-lg font-mono tracking-wide"
    placeholder={isSeatSliderZone ? "Scan or type the code\u2026" : "Scan here..."}
    value={form.batchCode}
    onChange={(e) => {
      update("batchCode", e.target.value);
      setAutoFetched(false);
    }}
    onKeyDown={(e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        handleScan();
      }
    }}
  />
            <button
    type="button"
    onClick={() => setCameraOpen("scan")}
    className={`mt-1.5 inline-flex items-center gap-1.5 text-sm font-semibold rounded-lg px-3 py-1.5 border ${isSeatSliderZone ? "text-sky-700 hover:text-sky-800 border-sky-200 hover:border-sky-300 bg-sky-50" : "text-red-600 hover:text-red-700 border-red-200 hover:border-red-300 bg-red-50"}`}
  >
              {isSeatSliderZone ? "\u{1F4F7} Scan 2D Code (QR / DataMatrix)" : "\u{1F4F7} Scan Bar Code with Camera"}
            </button>
            {lastRawScan && <div className="mt-2 rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5">
                <div className="text-[13px] font-bold uppercase tracking-wide text-sky-700">
                  Raw code scan · {lastRawScan.text.length} chars
                </div>
                <div className="text-[13px] font-mono break-all text-slate-800">{lastRawScan.text || "(empty)"}</div>
                <div className="text-[13px] text-slate-500 mt-0.5">
                  This is exactly what the camera read. If the fields below did not fill, send this line to
                  IT so the label format can be mapped.
                </div>
              </div>}
            {carry && <div className="mt-2 flex items-start gap-2 rounded-lg border border-emerald-300 bg-emerald-50 px-2.5 py-1.5 text-[13px] text-emerald-900">
                <span className="flex-1">
                  <b>Same details as {carry.token}</b> — station, defect, qty, operator and line leader are copied.
                  Scan this part&rsquo;s code, check, then Save.
                </span>
                <button
    type="button"
    onClick={() => {
      resetForKeepGoing();
      setForm((f) => ({ ...f, machineId: "", modelId: "", lineLeader: session.name ?? "" }));
    }}
    className="shrink-0 rounded-md border border-emerald-400 bg-white px-2 py-0.5 text-[12px] font-bold text-emerald-800 hover:bg-emerald-100"
  >
                  Clear details
                </button>
              </div>}
            {looking && <p className="text-xs text-slate-400 mt-1">Looking up Bar Code...</p>}
            {scanSegments && scanSegments.length > 0 && <ScanCodeMap segments={scanSegments} />}
            {autoFetchedNote && <p className="text-xs text-amber-600 mt-1">{autoFetchedNote}</p>}
            {msgFromScan && message?.type === "err" && <p className="text-sm font-semibold text-red-600 mt-1">{message.text}</p>}
            {showAutoFields && <button type="button" onClick={() => setAutoFetched(false)} className="text-xs text-slate-500 hover:underline mt-1">
                Edit auto-detected fields manually
              </button>}
          </section>}

        {mode === "MANUAL" && <section>
            <label className="block text-xs font-semibold text-slate-700 mb-1">
              Manual Identification (if no Bar Code available)
            </label>
            <input
    className="input"
    placeholder="Describe how this part is identified (e.g. tag no., visual mark)"
    value={form.manualIdNote}
    onChange={(e) => update("manualIdNote", e.target.value)}
  />
          </section>}

            <SectionCard title={mode === "SCAN" ? "\u2460 From the scan" : "\u2460 Location & Product"}>
              {
    /* One box per row beside the right column; two per row when the columns stack. */
  }
              <div className="grid grid-cols-2 lg:grid-cols-1 gap-x-3 gap-y-2">
            <Field label="Zone" required>
              {showAutoFields ? <ReadOnlyValue value={zones.find((z) => z.id === form.zoneId)?.name} /> : <select className="input" value={form.zoneId} onChange={(e) => onZoneChange(e.target.value)} required>
                  <option value="">Select Zone</option>
                  {zones.map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
                </select>}
            </Field>
            <Field label="Production Line" required mark={voiceMark("line")}>
              {showAutoFields ? <ReadOnlyValue value={lineLabel?.name} /> : <select className="input" value={form.productionLineId} onChange={(e) => update("productionLineId", e.target.value)} required>
                  <option value="">Select Line</option>
                  {filteredLines.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
                </select>}
            </Field>
            {mode === "MANUAL" && stationField}
            {
    /* Two cells (14-Oct): master part names run ~100 characters and all rails start
       "RAIL SUB-ASSY FR…", so one ~155px cell on tab showed nothing that tells them apart.
       7 fields still fill 8 cells: 4 + 4 on tab/LED, one row on laptop. */
  }
            <div className="col-span-2 lg:col-span-1">
              <Field
    label="Part Name / Number"
    required
    mark={voiceMark("part")}
    hint={useStationParts ? `${stationPartOptions.length} parts at this station` : void 0}
  >
                {showAutoFields && form.partId ? <ReadOnlyValue value={partLabel ? <ErpName name={partLabel.partName} code={partLabel.partCode} /> : void 0} /> : <>
                    {
    /* key changes with the option set so React remounts the <select>. A
       native dropdown left open while its options change keeps painting the
       OLD list — which looked exactly like the station filter had failed. */
  }
                    <select
    key={`${useStationParts ? "station" : "all"}:${stationPartOptions.length}:${zoneNameSel}:${machineNameSel}`}
    className="input"
    value={partSelectValue}
    onChange={(e) => onPartChange(e.target.value)}
    required
  >
                      <option value="">Select Part</option>
                      {useStationParts ? (() => {
    const shortlist = scanPartCandidates ?? [];
    const picked = stationPartOptions.filter((o) => shortlist.includes(o.name));
    if (picked.length < 2) {
      return stationPartOptions.map((o) => <option key={o.value} value={o.value}>{optText(o)}</option>);
    }
    const rest = stationPartOptions.filter((o) => !shortlist.includes(o.name));
    return <>
                                <optgroup label="From the scanned code">
                                  {picked.map((o) => <option key={o.value} value={o.value}>{optText(o)}</option>)}
                                </optgroup>
                                <optgroup label="All parts at this station">
                                  {rest.map((o) => <option key={o.value} value={o.value}>{optText(o)}</option>)}
                                </optgroup>
                              </>;
  })() : partsForSelection.map((p) => <option key={p.id} value={p.id}>{erpText(erpMap, p.partName, p.partCode)}</option>)}
                    </select>
                    {
    /* (14-Oct) A closed select still cuts a long name, so the chosen part is also
       printed in full, wrapping at spaces — NO.1 / OTR / RH and the code stay readable. */
  }
                    {(partLabel || form.partNameFree) && <p className="mt-0.5 text-[13px] leading-snug text-slate-700">
                        <ErpName name={stationPartOptions.find((o) => o.value === partSelectValue)?.name ?? partLabel?.partName ?? form.partNameFree} code={partLabel?.partCode} />
                      </p>}
                  </>}
              </Field>
            </div>
            <div className="col-span-2 lg:col-span-1">
            <Field label="Shift" required mark={voiceMark("shift")}>
              {showAutoFields && form.shiftId ? <ReadOnlyValue value={shiftLabel?.name} /> : <>
                  <select className="input" value={form.shiftId} onChange={(e) => update("shiftId", e.target.value)} required>
                    <option value="">Select Shift</option>
                    {shiftsForZone.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                  </select>
                  {scanShiftHint && <p className="text-[13px] text-amber-600 mt-0.5">Code says <b>{scanShiftHint}</b> shift — pick the matching one.</p>}
                </>}
            </Field>
            </div>
              </div>
            </SectionCard>

        {
    /* Rejected-part photo — OPTIONAL in both modes. Live camera only (no gallery
       or file pick), so when taken the image is genuinely of the part just
       rejected. It stays with the Red Bin number through every stage. */
  }
        <SectionCard title={<>Rejected Part Photo <span className="text-slate-400 text-xs font-normal">(optional)</span></>}>
          <div className="flex flex-wrap items-center gap-4">
            <div className="flex flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <button
    type="button"
    onClick={() => setPhotoCameraOpen(true)}
    className="inline-flex items-center gap-1.5 bg-red-600 hover:bg-red-700 text-white text-sm font-medium px-3 py-1.5 rounded"
  >
                  📷 {photo ? "Retake Photo" : "Take Photo"}
                </button>
                {photo && <button type="button" onClick={clearPhoto} className="text-xs text-slate-500 hover:text-red-600 underline">
                    Remove
                  </button>}
              </div>
              <p className="text-[13px] text-slate-500 max-w-xs">
                Take a live photo of the rejected part with the camera — this is its traceability and stays with the Red Bin number through every stage.
                {!photo && <span className="text-slate-500 font-medium"> Optional — you can save without a photo.</span>}
                {photo && <span className="text-green-700 font-medium"> ✓ Photo captured.</span>}
              </p>
            </div>
            {photoPreview && // eslint-disable-next-line @next/next/no-img-element
  <img src={photoPreview} alt="Rejected part" className="h-24 w-24 object-cover rounded border border-slate-300" />}
          </div>
        </SectionCard>
          </div>
        </div>

        <div className="min-w-0 space-y-2.5 bg-white border border-slate-200 rounded-lg shadow-sm p-3">
        <VoiceFillBar key={`${form.zoneId}:${voiceEpoch}`} disabled={!form.zoneId} onHeard={applyVoice} />

          <SectionCard title="② Line leader fills">
            {
    /* One box below the other, in the order they are filled and spoken (user, 2026-10-16):
       Station, Qty, Planned / Unplanned, Remark (planned only), Defect, Category, Reason, Operator,
       then the optional Why, Line Leader and Model last (24/25-Oct). Each row puts its name beside the box, so the list still fits
       the screen; on a phone the name goes above. */
  }
            <FieldRowContext.Provider value={true}>
            <div className="flex flex-col gap-y-1.5">
              {mode === "SCAN" && stationField}
            <Field label="Reject Qty" required mark={voiceMark("qty")}>
              {qtyLocked ? <div className="flex items-center gap-2">
                  <input type="number" className="input bg-slate-100 text-slate-700 cursor-not-allowed" value="1" readOnly aria-readonly title="One bar code = one part" />
                  <span className="whitespace-nowrap text-[11px] font-semibold text-slate-500">1 per bar code</span>
                </div> : (
    // − / + beside the box (user, 10-Dec-2026, for 2UA Recliner).
    <div className="flex items-center gap-1.5">
                  <button
      type="button"
      aria-label="Qty minus one"
      onClick={() => update("qty", String(Math.max(1, (parseInt(form.qty, 10) || 1) - 1)))}
      className="shrink-0 w-10 h-10 rounded-lg border border-slate-300 bg-white text-xl font-bold text-slate-700 hover:bg-slate-50 active:bg-slate-100"
    >−</button>
                  <input type="number" min={1} className="input text-center" placeholder=" " value={form.qty} onChange={(e) => update("qty", e.target.value)} required />
                  <button
      type="button"
      aria-label="Qty plus one"
      onClick={() => update("qty", String(Math.min(1e3, (parseInt(form.qty, 10) || 0) + 1)))}
      className="shrink-0 w-10 h-10 rounded-lg border border-slate-300 bg-white text-xl font-bold text-slate-700 hover:bg-slate-50 active:bg-slate-100"
    >+</button>
                </div>
  )}
            </Field>
            {
    /* Category BEFORE the defect: is this a planned or an unplanned rejection?
       A remark box is offered for both, filled by the production line leader. */
  }
            <Field label="Planned / Unplanned Rejection" required mark={voiceMark("plan")}>
              <select
    className="input"
    value={form.rejectionPlanType}
    onChange={(e) => {
      update("rejectionPlanType", e.target.value);
      if (e.target.value !== "PLANNED") update("rejectionPlanRemark", "");
    }}
    required
  >
                <option value="">Select</option>
                <option value="PLANNED">Planned</option>
                <option value="UNPLANNED">Unplanned</option>
              </select>
            </Field>
            {
    /* Remark only for a PLANNED rejection (user, 2026-10-24); hidden — and cleared — otherwise. */
  }
            {isPlanned && <div className="col-span-2 sm:col-span-3">
              <Field label="Remark" required={isPlanned} mark={voiceMark("remark")}>
                <input
    className="input"
    placeholder={isPlanned ? "Why is this rejection planned? (e.g. trial / setup / engineering) \u2014 required\u2026" : form.rejectionPlanType === "UNPLANNED" ? "Line leader's remark (optional)\u2026" : "Remark (planned / unplanned reason)\u2026"}
    value={form.rejectionPlanRemark}
    onChange={(e) => update("rejectionPlanRemark", e.target.value)}
    required={isPlanned}
  />
              </Field>
            </div>}
            {isPlanned && <div className="col-span-2 sm:col-span-3">
                <p className="text-[13px] text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 leading-snug">
                  ℹ <b>Planned / trial rejection</b> — goes to the Quality Red Bin for the Scrap / Dismantle decision like any rejection, marked <b>Planned</b>. It does NOT count in PPM / QPR / COPQ. Remark is required; Defect, 6M Reason and Why are optional.
                </p>
              </div>}
            {
    /* Defect analysis (Defect / Category / 6M Reason / Why): required for an Unplanned
       rejection. A Planned (trial) one shows them too, optional, so the trial can be recorded
       (user, 2026-10-16) — saved on its own log only, never the Red Bin / QPR / PPM / COPQ. */
  }
                <Field
    label="Defect"
    required={!isPlanned}
    mark={voiceMark("defect")}
    hint={defectsAreStationScoped ? `${defectOptions.length} defects at this station` : machineNameSel ? `All ${defectOptions.length} zone defects (no station list matched)` : void 0}
  >
                  {
    /* Search at the top of the box: matches the defects this box offers, in every zone. */
  }
                  <div className="relative mb-1">
                    <input
    type="search"
    className="w-full rounded-md border border-slate-300 px-[0.6rem] py-[0.3rem] text-[0.8125rem] focus:outline-none focus:border-red-600"
    placeholder="🔍 Search defect — type a few letters"
    value={defectQuery}
    onChange={(e) => {
      const r = e.currentTarget.getBoundingClientRect();
      setDefectListUp(window.innerHeight - r.bottom < 240 && r.top > window.innerHeight - r.bottom);
      setDefectQuery(e.target.value);
    }}
    onKeyDown={(e) => {
      if (e.key === "Escape") setDefectQuery("");
      if (e.key !== "Enter") return;
      e.preventDefault();
      const s = defectSearch(defectQuery);
      const first = s.here[0] ?? s.master[0];
      if (first) {
        pickMasterDefect(first);
        setDefectQuery("");
      }
    }}
  />
                    {defectQuery.trim() && (() => {
    const q = defectQuery.trim();
    const { here, master, same } = defectSearch(q);
    return <ul className={`absolute z-30 left-0 right-0 ${defectListUp ? "bottom-full mb-0.5" : "top-full mt-0.5"} max-h-64 overflow-auto rounded-md border border-slate-200 bg-white shadow-lg text-[0.8125rem]`}>
                          {here.map((d) => <li key={d.id}>
                              <button type="button" className="w-full text-left px-3 py-1.5 hover:bg-red-50" onClick={() => {
      onDefectChange(d.id);
      setDefectQuery("");
    }}>
                                {d.name.trim()}{d.category === "A" ? "  \u2B24 Maru-A" : ""}
                              </button>
                            </li>)}
                          {master.length > 0 && <li className="px-3 pt-1.5 pb-0.5 text-[10.5px] font-bold uppercase tracking-wide text-slate-400 border-t border-slate-100">In the master — not yet at this station</li>}
                          {master.map((d) => <li key={d.id}>
                              <button type="button" className="w-full text-left px-3 py-1.5 hover:bg-red-50" onClick={() => {
      pickMasterDefect(d);
      setDefectQuery("");
    }}>
                                {d.name.trim()}{d.category === "A" ? "  \u2B24 Maru-A" : ""}
                              </button>
                            </li>)}
                          {!here.length && !master.length && <li className="px-3 py-1.5 text-slate-500">No defect in the master looks like “{q}”</li>}
                          {!same && <li className="border-t border-slate-100">
                              <button
      type="button"
      className="w-full text-left px-3 py-1.5 text-[12px] text-slate-600 hover:bg-amber-50"
      onClick={() => {
        onDefectChange("__OTHERS__");
        setForm((f) => ({ ...f, customDefectName: q }));
        setDefectQuery("");
      }}
    >
                                ➕ Not in the list — add “{q}” as a new defect
                              </button>
                            </li>}
                        </ul>;
  })()}
                  </div>
                  <select className="input" value={form.defectId} onChange={(e) => onDefectChange(e.target.value)} required={!isPlanned}>
                    <option value="">Select Defect</option>
                    {
    /* Maru-A is flagged in the list itself — it decides the whole downstream
       flow (scrap only, QPR at one piece), so it must be visible before the
       Line Leader picks, not only after. */
  }
                    {defectOptions.map((d) => <option key={d.id} value={d.id}>
                        {d.name.trim()}{d.category === "A" ? "  \u2B24 Maru-A" : ""}
                      </option>)}
                    <option value="__OTHERS__">➕ Add new defect (saved for this station)</option>
                  </select>
                  {form.defectId === "__OTHERS__" && <>
                      <input
    className="input mt-1"
    placeholder="Type defect name — names already in the master show first"
    value={form.customDefectName}
    onChange={(e) => update("customDefectName", e.target.value)}
    required
  />
                      {(() => {
    const typed = form.customDefectName.trim();
    if (typed.length < 2) return null;
    const { here, master, same } = defectSearch(typed);
    if (same) return <p className="mt-1 rounded bg-emerald-50 px-2 py-1 text-[11.5px] font-semibold text-emerald-800">
                            ✓ Already in the master as “{same.name.trim()}” — this entry uses it, no new defect is made.
                          </p>;
    const alike = [...here, ...master].slice(0, 6);
    if (!alike.length) return <p className="mt-1 text-[11.5px] text-amber-700">Not in the master — it will be saved as a new defect.</p>;
    return <div className="mt-1 rounded border border-amber-200 bg-amber-50 px-2 py-1.5">
                            <p className="text-[11.5px] font-semibold text-amber-800">Already in the master — pick one if it is the same defect:</p>
                            <div className="mt-1 flex flex-wrap gap-1">
                              {alike.map((d) => <button
      key={d.id}
      type="button"
      onClick={() => pickMasterDefect(d)}
      className="rounded-full border border-amber-300 bg-white px-2 py-0.5 text-[11.5px] text-slate-800 hover:bg-amber-100"
    >
                                  {d.name.trim()}
                                </button>)}
                            </div>
                          </div>;
  })()}
                      {
    /* Saved by the entry itself: into the Defect master and onto this station's list. */
  }
                      <p className="mt-1 text-[11.5px] text-slate-500">
                        {isPlanned ? "Recorded on this planned entry only \u2014 not added to the station's list." : machineNameSel ? <>Saved with this entry for <b>{machineNameSel}</b> — offered at this station from then on.</> : "Pick the Machine / Station first, so the new defect is saved for that station."}
                      </p>
                    </>}
                </Field>
                <Field label="Defect Category" required={!isPlanned}>
                  {form.defectId === "__OTHERS__" ? <select className="input" value={form.customDefectCategory} onChange={(e) => update("customDefectCategory", e.target.value)} required>
                      <option value="A">Maru-A Defect</option>
                      <option value="F">Functional Defect</option>
                      <option value="G">General Defect</option>
                    </select> : <AutoDerivedValue value={selectedDefect ? CATEGORY_LABELS[isPowerCut(selectedDefect.name) ? "G" : selectedDefect.category] : void 0} placeholder="Select a defect first" />}
                </Field>
                <Field label="Rejection Reason (6M)" required={!isPlanned} mark={voiceMark("reason")}>
                  <select className="input" value={form.reasonId} onChange={(e) => update("reasonId", e.target.value)} required={!isPlanned}>
                    <option value="">Select Reason</option>
                    {
    /* With a Power Cut defect the reason can only be "Power Cut"; with any other
       defect that reason is not offered. */
  }
                    {reasons.filter((r) => isPowerCut(selectedDefect?.name) && powerCutReasonId ? r.id === powerCutReasonId : r.id !== powerCutReasonId).map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                  </select>
                </Field>
            {
    /* Mandatory boxes first, optional ones (Why, Line Leader, Model) after (user, 2026-10-25). */
  }
            <Field label="Operator" required mark={voiceMark("operator")}>
              <ZoneNamePicker zoneId={form.zoneId} kind="OPERATOR" value={form.operator} onChange={(v) => update("operator", v)} placeholder="Select Operator" required />
            </Field>
              <div className="col-span-2 sm:col-span-3">
                {
    /* Mandatory (user, 10-Dec-2026); was optional from 25-Oct. A planned entry gives its remark instead. */
  }
                <Field label="Why? (Explain why this defect happened)" required={!isPlanned} mark={voiceMark("why")}>
                  <textarea
    className="input resize-none"
    rows={1}
    placeholder="e.g. Operator missed greasing step due to distraction / fixture wear caused misalignment..."
    value={form.rejectionWhy}
    onChange={(e) => update("rejectionWhy", e.target.value)}
  />
                </Field>
              </div>
            <Field label="Production Line Leader" required mark={voiceMark("leader")}>
              {
    /* Mandatory (user, 3-Dec-2026); opens with the login name so nothing extra is typed. */
  }
              <ZoneNamePicker zoneId={form.zoneId} kind="LEADER" value={form.lineLeader} onChange={(v) => update("lineLeader", v)} placeholder="Select Line Leader" required />
            </Field>
            {modelField}
            </div>
            </FieldRowContext.Provider>
          </SectionCard>

        <div className="flex items-center justify-between gap-4 pt-0.5">
          {message && !(msgFromScan && mode === "SCAN" && message.type === "err") ? <p className={`text-sm font-medium ${message.type === "ok" ? "text-green-700" : "text-red-600"}`}>{message.text}</p> : <span />}

          <button
    type="submit"
    disabled={submitting}
    className="bg-red-600 hover:bg-red-700 text-white font-semibold text-sm px-6 py-2 rounded-lg shadow-sm disabled:opacity-50 transition-colors shrink-0"
  >
            {submitting ? "Saving..." : "Save Rejection Entry"}
          </button>
        </div>
        </div>
      </form>
    </div>{
    /* end zoomed content wrapper */
  }

      {
    /* Fixed overlays are rendered OUTSIDE the zoomed wrapper so their full-screen backdrops and
       modal sizes are never shrunk by the auto-fit zoom. */
  }
      {cameraOpen === "scan" && <BarcodeScanner onDetected={onCameraDetected} onClose={() => setCameraOpen(null)} />}
      <CameraCapture open={photoCameraOpen} onCapture={onPhotoCaptured} onClose={() => setPhotoCameraOpen(false)} />

      {
    /* Bar code already scanned — full stop. Outside the zoomed form, like the dialogs around it. */
  }
      {dupScan && (() => {
    const at = new Date(dupScan.scannedAt);
    const date = at.toLocaleDateString("en-GB", { timeZone: "Asia/Kolkata" });
    const time = at.toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" });
    return <div className="fixed inset-0 z-[80] flex items-center justify-center p-4" style={{ background: "rgba(2,6,23,.72)" }} role="alertdialog" aria-label="Bar code already scanned">
            <div className="w-full max-w-xl overflow-hidden rounded-2xl bg-white text-center shadow-2xl" style={{ border: "4px solid #dc2626" }}>
              <div className="px-4 py-4" style={{ background: "#dc2626" }}>
                <div className="text-5xl leading-none" aria-hidden="true">⛔</div>
                <h2 className="blink-attn mt-1 text-2xl font-extrabold" style={{ color: "#ffffff" }}>BAR CODE ALREADY SCANNED</h2>
              </div>
              <div className="px-5 py-4">
                <p className="mb-3 inline-block break-all rounded-lg bg-slate-100 px-3 py-2 font-mono text-lg font-bold text-slate-800">{dupScan.batchCode}</p>
                <div className="mb-3 grid grid-cols-2 gap-2.5">
                  <div className="rounded-xl border border-red-200 bg-red-50 p-2.5">
                    <span className="block text-[11.5px] font-extrabold tracking-widest" style={{ color: "#991b1b" }}>DATE</span>
                    <b className="text-2xl" style={{ color: "#7f1d1d" }}>{date}</b>
                  </div>
                  <div className="rounded-xl border border-red-200 bg-red-50 p-2.5">
                    <span className="block text-[11.5px] font-extrabold tracking-widest" style={{ color: "#991b1b" }}>TIME</span>
                    <b className="text-2xl" style={{ color: "#7f1d1d" }}>{time}</b>
                  </div>
                </div>
                <p className="text-[14px] leading-relaxed text-slate-600">
                  Red Bin No. <b className="text-slate-800">{dupScan.redBinNumber}</b>
                  {dupScan.line ? <> · {dupScan.line}</> : null}{dupScan.shift ? <> · Shift {dupScan.shift}</> : null}
                  {dupScan.byName ? <> · entered by <b className="text-slate-800">{dupScan.byName}</b></> : null}
                  <br />Now at: <b className="text-slate-800">{dupScan.nowAt}</b>
                </p>
                <p className="mt-3 text-xl font-extrabold" style={{ color: "#b91c1c" }}>Do not scan it again.</p>
              </div>
              <div className="flex flex-wrap justify-center gap-2.5 border-t border-slate-200 bg-slate-50 p-3.5">
                <button type="button" autoFocus onClick={clearDuplicate} className="rounded-xl px-6 py-2.5 text-[15px] font-extrabold" style={{ background: "#dc2626", color: "#ffffff" }}>OK — scan next part</button>
                {rescanAllowed() && <button type="button" onClick={treatAsNewCode} className="rounded-xl border-2 border-slate-300 bg-white px-5 py-2.5 text-[14px] font-extrabold text-slate-700 hover:bg-slate-100">Disable this check — treat as a new bar code</button>}
              </div>
            </div>
          </div>;
  })()}

      {
    /* Planned rejection: ask before saving. Outside the zoomed form, like the dialogs around it. */
  }
      {plannedConfirm && (() => {
    const part = parts.find((p) => p.id === form.partId);
    const facts = [
      `${form.qty || "?"} pcs`,
      part?.partName ?? (form.partNameFree || null),
      lines.find((l) => l.id === form.productionLineId)?.name ?? null,
      shifts.find((x) => x.id === form.shiftId)?.name ? `shift ${shifts.find((x) => x.id === form.shiftId)?.name}` : null,
      form.defectId === "__OTHERS__" ? form.customDefectName.trim() || null : defectOptions.some((d) => d.id === form.defectId) ? defects.find((d) => d.id === form.defectId)?.name.trim() ?? null : null
    ].filter(Boolean).join(" \xB7 ");
    return <div className="fixed inset-0 z-50 bg-black/55 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-label="Confirm planned rejection">
            <div className="bg-white rounded-2xl shadow-2xl w-full max-w-md overflow-hidden">
              <div className="px-5 py-3.5 text-white" style={{ background: "#0f172a" }}>
                {
      /* Blinks for as long as the popup is open (user, 2026-10-07): this is the one line
         that must not be read past. */
    }
                <p className="text-[17px] font-extrabold blink-attn" style={{ color: "#fde047" }}>Confirm planned rejection</p>
                <p className="text-[12px] mt-0.5" style={{ color: "#cbd5e1" }}>{facts}</p>
              </div>
              <div className="p-5">
                {
      /* The red explanation box was removed at the user's request (2026-10-07) — the form
         already carries the same note beside the Planned field. */
    }
                <label className="flex items-center gap-2.5 text-[14px] font-bold text-slate-800 cursor-pointer select-none">
                  <input type="checkbox" checked={plannedTick} onChange={(e) => setPlannedTick(e.target.checked)} className="w-5 h-5 shrink-0 accent-green-600" />
                  This is a trial / setup reject — not a real line rejection.
                </label>
                <div className="flex gap-2.5 mt-4">
                  <button
      type="button"
      onClick={() => setPlannedConfirm(false)}
      className="flex-1 rounded-xl border border-slate-300 bg-white py-2.5 text-[14px] font-extrabold text-slate-700 hover:bg-slate-50"
    >
                    Go back &amp; change
                  </button>
                  <button
      type="button"
      disabled={!plannedTick || submitting}
      onClick={() => submit(void 0, true)}
      className="flex-1 rounded-xl py-2.5 text-[14px] font-extrabold text-white disabled:opacity-40 disabled:cursor-not-allowed"
      style={{ background: "#d97706" }}
    >
                    {submitting ? "Saving\u2026" : "Save as Planned"}
                  </button>
                </div>
                <p className="text-[12px] text-slate-400 text-center mt-2">&ldquo;Save as Planned&rdquo; unlocks after the tick. Nothing is saved until then.</p>
              </div>
            </div>
          </div>;
  })()}

      {
    /* Success dialog: shows the new Red Bin token. The form underneath is already
       reset, so dismissing this starts a fresh entry. */
  }
      {saved && <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4" onClick={() => {
    setSaved(null);
    scanInputRef.current?.focus();
  }}>
          {
    /* Reused Red Bin parts inside this assembly — information popup above the saved card (23-Oct). */
  }
          {saved?.code && !saved.planned && <ReusedPartsNotice codes={[saved.code]} excludeRecordId={saved.id} />}
          <div className="relative bg-white rounded-2xl shadow-2xl w-full max-w-md text-center p-6" onClick={(e) => e.stopPropagation()}>
            {
    /* Top-right Back — closes the dialog and FULLY resets the form (station context too). */
  }
            <button
    type="button"
    aria-label="Back"
    title="Back"
    onClick={() => {
      setSaved(null);
      stopCarry();
      resetForKeepGoing();
      setMode(defaultModeForZone(zones.find((z) => z.id === (session.zoneId ?? ""))?.name));
      setForm((f) => ({ ...f, zoneId: session.zoneId ?? "", shiftId: "", productionLineId: "", machineId: "", modelId: "", lineLeader: session.name ?? "" }));
      setPhoto(null);
      setPhotoPreview("");
      scanInputRef.current?.focus();
    }}
    className="absolute top-3 right-3 inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1 text-[13px] font-semibold text-slate-600 hover:bg-slate-50"
  >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M15 18l-6-6 6-6" /></svg>Back
            </button>
            <div className="mx-auto w-14 h-14 rounded-full bg-green-100 grid place-items-center mb-3">
              <svg viewBox="0 0 24 24" width="30" height="30" fill="none" stroke="#16a34a" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5" /></svg>
            </div>
            <h3 className="text-lg font-bold text-slate-800">{saved.planned ? "Planned Rejection Saved" : "Rejection Saved"}</h3>
            <p className="text-xs text-slate-500 mt-0.5">{saved.planned ? "Sent to the Quality Red Bin for the decision \u2014 marked Planned, not counted in PPM / QPR / COPQ." : "The NG part is now in the Red Bin traceability system."}</p>
            {
    /* The part's own code, drawn as it sits on the part (Sample A, user 28-Nov-2026). */
  }
            {saved.code && <CodePlate code={saved.code} kind={saved.codeKind ?? "datamatrix"} part={saved.part} />}
            <div className="my-4 rounded-xl border border-slate-200 bg-slate-50 py-3">
              <p className="text-[13px] font-bold uppercase tracking-wide text-slate-400">Red Bin Number (Token)</p>
              {
    /* The Red Bin number is now RB01/Z1/30.09.26/L3/A — five segments, ~21 characters.
       One size smaller below sm so it can never spill out of this box on a tablet. */
  }
              <p className="text-xl sm:text-2xl font-extrabold tracking-tight text-slate-900 font-mono mt-0.5 px-3">{saved.token}</p>
            </div>
            {saved.note && <p className="text-xs text-slate-500 mb-3">{saved.note}</p>}
            {
    /* After Save: "Next bar code — same details" (Scan tab) beside "Enter a new rejection". The
       "Quality — Take Decision" button (Sample S3, 25-Oct) was removed (user, 28-Nov-2026: not required). */
  }
            {(() => {
    const btn = "flex items-center gap-2.5 rounded-xl border-2 px-3 py-2.5 text-left text-[14px] font-extrabold leading-tight";
    return <div className={`grid gap-2.5 ${mode === "SCAN" ? "grid-cols-2" : ""}`}>
                  {mode === "SCAN" && <button
      type="button"
      onClick={startNextWithSameDetails}
      className={`${btn} border-emerald-400 bg-emerald-50 text-emerald-800 hover:bg-emerald-100`}
    >
                      <span className="text-[26px] leading-none" aria-hidden="true">＋</span>
                      <span>Next bar code — same details<small className="mt-0.5 block text-[11.5px] font-semibold opacity-80">Scan the next part; station, defect, operator … are copied</small></span>
                    </button>}
                  <button type="button" onClick={() => {
      setSaved(null);
      stopCarry();
      if (isSeatSliderZone) setCameraOpen("scan");
      else scanInputRef.current?.focus();
    }} className={`${btn} border-red-300 bg-red-50 text-red-800 hover:bg-red-100`}>
                    <span className="text-[26px] leading-none" aria-hidden="true">＋</span>
                    <span>Enter a new rejection<small className="mt-0.5 block text-[11.5px] font-semibold opacity-80">Same zone and line stay selected</small></span>
                  </button>
                </div>;
  })()}
          </div>
        </div>}

      <style>{`
        .rbx .input {
          width: 100%;
          border: 1px solid #cbd5e1;
          border-radius: 0.375rem;
          padding: 0.4rem 0.6rem;
          font-size: 0.8125rem;
          line-height: 1.25rem;
          transition: border-color 0.15s;
        }
        .rbx .input:focus {
          outline: none;
          border-color: #dc2626;
          box-shadow: 0 0 0 3px rgba(220, 38, 38, 0.1);
        }
        .rbx .input:disabled {
          background-color: #f8fafc;
          color: #94a3b8;
        }
      `}</style>
    </div>;
}
function ScanCodeMap({ segments }) {
  const TONE = {
    // Green = it filled a box on this form. Red = it is what named the part. Plain = traceability.
    fill: { box: "border-emerald-300 bg-emerald-50/60", what: "text-emerald-600", val: "text-emerald-700" },
    part: { box: "border-red-300 bg-red-50/60", what: "text-red-600", val: "text-red-700" },
    info: { box: "border-slate-300 bg-white", what: "text-slate-400", val: "text-slate-600" }
  };
  return <div className="mt-2">
      <div className="flex flex-wrap gap-[3px] items-stretch">
        {segments.map((s, i) => <div
    key={`${i}-${s.code}`}
    title={`${s.code} \u2014 ${s.what}: ${s.value}`}
    style={{ flexGrow: Math.max(1, s.code.length), flexBasis: 0, minWidth: 54 }}
    className={`rounded-md border px-1 pt-1 pb-1.5 text-center overflow-hidden ${TONE[s.kind].box}`}
  >
            <div className="font-mono text-[15px] font-extrabold tracking-wider text-slate-900 leading-none">{s.code}</div>
            {
    /* One line, always — a heading that wrapped would make its box taller than the rest and
       break the strip's single row. "Part Sr. No" is the longest one. */
  }
            <div className={`text-[9px] font-extrabold uppercase tracking-wide mt-[3px] leading-none truncate ${TONE[s.kind].what}`}>{s.what}</div>
            {
    /* (14-Oct) The value wraps at its space instead: on tab the SS/DS box is ~44px inside and
       "Single side" was cut. The row is items-stretch, so the boxes stay one height. */
  }
            <div className={`text-[11.5px] font-bold leading-tight mt-[1px] break-words ${TONE[s.kind].val}`}>{s.short}</div>
          </div>)}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-0.5 text-[11px] text-slate-500 mt-1">
        <span><span className="inline-block w-2.5 h-2.5 rounded-sm border border-emerald-300 bg-emerald-50 align-[-1px] mr-1" />filled into the form</span>
        <span><span className="inline-block w-2.5 h-2.5 rounded-sm border border-red-300 bg-red-50 align-[-1px] mr-1" />named the part</span>
        <span><span className="inline-block w-2.5 h-2.5 rounded-sm border border-slate-300 bg-white align-[-1px] mr-1" />traceability only</span>
      </div>
    </div>;
}
function SectionCard({ title, children }) {
  return <section className="border border-slate-100 rounded-md p-2.5 bg-slate-50/50">
      <h2 className="text-xs font-bold text-slate-700 uppercase tracking-wide mb-2">{title}</h2>
      {children}
    </section>;
}
const FieldRowContext = createContext(false);
function Field({ label, required, hint, mark, children }) {
  const row = useContext(FieldRowContext);
  return <div className={row ? "sm:grid sm:grid-cols-[11.5rem_minmax(0,1fr)] sm:items-start sm:gap-x-3" : void 0}>
      <label className={`block text-xs font-semibold text-slate-600 mb-0.5 leading-tight ${row ? "sm:mb-0 sm:pt-2" : ""}`} title={label}>
        {label} {required && <span className="text-red-500">*</span>}
        {
    /* Filled by "Speak to fill" (green), or heard nothing for this required box (amber). */
  }
        {mark === "voice" && <span className="ml-1 rounded bg-green-100 px-1 text-[11px] font-extrabold text-green-700">🎤 voice</span>}
        {mark === "spoken" && <span className="ml-1 rounded bg-green-100 px-1 text-[11px] font-extrabold text-green-700">🎤 voice — check spelling</span>}
        {mark === "miss" && <span className="ml-1 rounded bg-amber-100 px-1 text-[11px] font-extrabold text-amber-800">pick ▾</span>}
        {mark === "wait" && <span className="ml-1 rounded bg-indigo-100 px-1 text-[11px] font-extrabold text-indigo-700">🎤 say the value…</span>}
      </label>
      <div className="min-w-0">
        {
    /* Always this one wrapper — swapping it in and out remounted the box and dropped the cursor. */
  }
        <div className={mark ? `rounded-md ring-2 ${mark === "voice" || mark === "spoken" ? "ring-green-400" : mark === "wait" ? "ring-indigo-500" : "ring-amber-400"}` : void 0}>{children}</div>
        {
    /* Says how the list was narrowed, so a short dropdown never looks like data is missing. */
  }
        {hint && <p className="text-[13px] text-slate-500 mt-0.5 leading-snug" title={hint}>{hint}</p>}
      </div>
    </div>;
}
function ReadOnlyValue({ value }) {
  return (
    // (14-Oct) Wraps instead of truncating: on tab "Zone 1 - Seat Slider" and the long scanned part
    // name were cut. The AUTO badge drops below the value when both do not fit.
    <div className="w-full border border-green-200 bg-green-50 rounded-md px-2.5 py-1.5 text-[13px] text-green-800 flex flex-wrap items-center justify-between gap-x-1">
      <span className="min-w-0 break-words leading-tight">{value ?? "-"}</span>
      <span className="text-[13px] text-green-500 font-semibold uppercase shrink-0">Auto</span>
    </div>
  );
}
function AutoDerivedValue({ value, placeholder }) {
  return (
    // (14-Oct) The FROM DEFECT badge left ~35px on tab, so "Functional Defect" showed 3-4 letters.
    // It now moves under the value when both do not fit; the value is never cut.
    <div className="w-full border border-slate-200 bg-slate-50 rounded-md px-2.5 py-1.5 text-[13px] text-slate-700 flex flex-wrap items-center justify-between gap-x-1">
      <span className={`min-w-0 break-words leading-tight ${value ? "" : "text-slate-400"}`}>{value ?? placeholder}</span>
      {value && <span className="text-[13px] text-slate-400 font-semibold uppercase shrink-0">From Defect</span>}
    </div>
  );
}
function ZoneNamePicker({ zoneId, kind, value, onChange, placeholder, required }) {
  const [names, setNames] = useState([]);
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!zoneId) {
      setNames([]);
      return;
    }
    let alive = true;
    rbFetch(`/api/line-leaders?zoneId=${encodeURIComponent(zoneId)}&kind=${kind}`, { cache: "no-store" }).then((r) => r.ok ? r.json() : null).then((j) => {
      if (alive && j) setNames(j.names ?? []);
    }).catch(() => {
    });
    return () => {
      alive = false;
    };
  }, [zoneId, kind]);
  async function add() {
    const name = draft.trim();
    if (name.length < 2) {
      setErr("Enter the name.");
      return;
    }
    setErr("");
    try {
      const r = await rbFetch("/api/line-leaders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ zoneId, kind, name }) });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) {
        setErr(j.error ?? "Could not add the name.");
        return;
      }
      setNames((l) => l.includes(j.name) ? l : [...l, j.name]);
      onChange(j.name);
      setDraft("");
      setAdding(false);
    } catch {
      setErr("Network error \u2014 try again.");
    }
  }
  return <>
      {adding ? <div className="flex gap-1.5">
          <input
    className="input"
    autoFocus
    placeholder={kind === "OPERATOR" ? "New operator name" : "New line leader name"}
    value={draft}
    onChange={(e) => setDraft(e.target.value)}
    onKeyDown={(e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        add();
      }
    }}
  />
          <button type="button" onClick={add} className="shrink-0 rounded-lg bg-green-600 px-3 text-sm font-bold text-white hover:bg-green-700">Add</button>
          <button type="button" onClick={() => {
    setAdding(false);
    setDraft("");
    setErr("");
  }} className="shrink-0 rounded-lg border border-slate-300 px-3 text-sm font-semibold text-slate-600">Cancel</button>
        </div> : <select
    className="input"
    value={value}
    required={required}
    onChange={(e) => {
      if (e.target.value === "__add") {
        setAdding(true);
        setErr("");
      } else onChange(e.target.value);
    }}
  >
          <option value="">{placeholder}</option>
          {names.map((n) => <option key={n} value={n}>{n}</option>)}
          {
    /* A name filled by voice / earlier that is not in the list stays visible. */
  }
          {value && !names.includes(value) && <option value={value}>{value}</option>}
          <option value="__add">＋ Add name</option>
        </select>}
      {err && <p className="mt-0.5 text-xs font-semibold text-red-600">{err}</p>}
    </>;
}
export {
  RejectionEntryForm as default
};

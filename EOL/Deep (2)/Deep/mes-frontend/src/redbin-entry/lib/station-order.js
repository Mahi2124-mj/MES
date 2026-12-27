// Ported from the Red Bin portal (src/lib/station-order.ts) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
const ORDER = [
  {
    // Seat Slider — user, 2026-10-13.
    zone: /seat\s*(slider|track)/i,
    steps: [
      /upper\s*rail.*greas/i,
      /lock\s*(bar)?\s*m[ae]ch/i,
      // Upper Rail Lock Mechanism
      /lower\s*rail.*greas/i,
      /seat\s*track\s*ass|ball\s*guide\s*insert/i,
      /semi\s*-?\s*auto/i,
      /manual\s*mov/i,
      /rivet/i,
      // Pop Riveting Stacking
      /final|eol|inspection/i
    ]
  },
  {
    // Thin / Round Recliner — ST#1 … ST#17 in process order (user, 2026-10-14; the plant's list is
    // in lib/data-patches.ts THIN_RECLINER_STATIONS), then ST#18, which the master already had.
    // Listed BEFORE Recliner: "Thin Recliner" also contains the word "Recliner", and the first zone
    // that matches wins.
    zone: /thin\s*recliner/i,
    // ST#18, the IFM step, is named "IFM Station" from 3-Dec-2026 — both names match the last step.
    steps: Array.from({ length: 18 }, (_, i) => new RegExp(i === 17 ? `st\\s*#?\\s*18\\b|\\bifm\\b` : `st\\s*#?\\s*${i + 1}\\b`, "i"))
  },
  {
    // Recliner — user, 2026-10-13. "BOP" is not a station on the line and has no place here.
    zone: /recliner/i,
    steps: [
      /projection/i,
      // Projection Welding washer & Arm
      /rc\s*0?1\b/i,
      // Robot Welding RC 01
      /rc\s*0?2\b/i,
      // Robot Welding Hook Spring RC 02
      /rc\s*0?3\b/i,
      // Greasing & Hinge pin insertion & push nut fitting RC 03
      /rc\s*0?4\b/i,
      // Robot Welding Release Arm RC 04
      /rc\s*0?5\b/i,
      // Greasing & Torsion Spring fitment RC 05
      /final|eol/i
      // Final Inspection (EOL)
    ]
  },
  {
    // Loop Pipe — user, 2026-10-14: Squeezing & Flaring -> Bending -> Squaring -> Slitting ->
    // Final Inspection. The master spells them "Squeezing & Floring", "Sliting", "Final Gauging".
    zone: /loop\s*pipe|loop\s*handle/i,
    steps: [/sq[ue]{1,2}ez/i, /bend/i, /squar/i, /slit/i, /final|gaug|inspection/i]
  },
  {
    // Gear Lifter — one station only, Bush Fitment (user, 2026-10-14).
    zone: /gear\s*lifter/i,
    steps: [/bush/i]
  },
  {
    // Sub Assembly — the station sheets' order, line by line (user, 12-Nov-2026: "us station tak ke
    // jitne bhi child parts lagte h vo bhi reject ho jaye, jaise Seat Slider"). One list serves every
    // line: Line-1/7 Reinforce → Rr Bolt → Fr Bolt → Upr Inr Bkt → Bolt Strength; Line-2/3 put the
    // L-Bracket where Line-1 has the Rr Bolt; Line-4 has both; Line-5/6 Upr+Reinforce → Rivet → Mag
    // Robot → Final. Nut Welding and Pin Stacking are one-station lines and need no place.
    zone: /sub\s*-?\s*ass/i,
    // 13-Nov-2026: the plant's "Sub Assy Station Names" sheet (lib/sub-assy-sheet.ts) — every line runs a
    // subset of this order: 4W Reinf.+Bolt → (Line-7 Rail+Reinf+FR+RR) → RR Bolt → L BRKT → FR Bolt →
    // Rail+Reinf(+L BRKT); 6W Rail+Reinf+L-BRKT / Reinf.+Rail → Stacking → Robot Welding; Final Inspection.
    steps: [
      /^reinf\.?\s*\+\s*\d+\s*bolt/i,
      /fr\s*bolt\s*\+\s*rr/i,
      /rail\s*\+\s*rr\s*1?\s*bolt/i,
      /^l\s*-?\s*brkt\s*\+\s*1?\s*bolt/i,
      /rail\s*\+\s*fr\s*1?\s*bolt/i,
      /^rail\s*\+\s*reinf/i,
      /^reinf\.?\s*\+\s*rail/i,
      /stacking/i,
      /robot\s*welding/i,
      /final/i
    ]
  },
  {
    // Press Shop — the eleven stations in process order (user, 2026-10-07).
    zone: /press\s*shop/i,
    steps: [/^blank/i, /1st/i, /2nd/i, /3rd/i, /4th/i, /5th/i, /6th/i, /7th/i, /8th/i, /pierc|9th/i, /final/i]
  }
];
function stationSeq(zone, process) {
  const z = ORDER.find((o) => o.zone.test(zone ?? ""));
  if (!z || !process) return null;
  const i = z.steps.findIndex((re) => re.test(process));
  return i < 0 ? null : i;
}
const P = {
  upperRail: { re: /upper\s*rail/i, name: "Upper Rail" },
  handleSupport: { re: /handle\s*support/i, name: "Handle Support" },
  springSupport: { re: /spring\s*support/i, name: "Spring Support" },
  lockBar: { re: /lock\s*bar/i, name: "Lock Bar" },
  lowerRail: { re: /lower\s*rail|lwr\s*rail/i, name: "Lower Rail" },
  ballGuide: { re: /ball\s*guide/i, name: "Ball Guide Assy" },
  lowerEndCap: { re: /lower\s*end\s*cap/i, name: "Lower End Cap" },
  lightEjector: { re: /light\s*ejector/i, name: "Light Ejector" },
  eRing: { re: /\be[\s-]*ring/i, name: "E-ring" },
  circlip: { re: /cir\s*clip/i, name: "Circlip" },
  harnessBkt: { re: /harness\s*b(kt|racket)/i, name: "Harness Bkt" },
  upperEndCap: { re: /upper\s*end\s*cap/i, name: "Upper End Cap" }
};
const SS_1 = [P.upperRail, P.handleSupport, P.springSupport];
const SS_2 = [...SS_1, P.lockBar];
const SS_3 = [P.lowerRail, ...SS_2];
const SS_4 = [P.ballGuide, ...SS_3];
const SS_6 = [...SS_4, P.lowerEndCap, P.lightEjector, P.eRing, P.circlip];
const SS_7 = [...SS_6, P.harnessBkt, P.upperEndCap];
const T = {
  lowerArm: { re: /lower\s*arm(?!\s*guide)/i, name: "Lower Arm" },
  lowerArmGuide: { re: /lower\s*arm\s*guide/i, name: "Lower Arm Guide" },
  mainPawl: { re: /main\s*pawl/i, name: "Main Pawl" },
  subPawl1: { re: /sub\s*pawl\s*-?\s*(?:#\s*)?1\b/i, name: "Sub Pawl 1" },
  subPawl2: { re: /sub\s*pawl\s*-?\s*(?:#\s*)?2\b/i, name: "Sub Pawl 2" },
  cam1: { re: /\bcam\s*-?\s*(?:#\s*)?1\b/i, name: "Cam #1" },
  cam2: { re: /\bcam\s*-?\s*(?:#\s*)?2\b/i, name: "Cam #2" },
  spacer: { re: /spacer/i, name: "Spacer" },
  dRatchet: { re: /\bd\s*-?\s*ratchet/i, name: "D-Ratchet" },
  ringPlate: { re: /ring\s*plate/i, name: "Ring Plate" },
  spiralSpring: { re: /spiral\s*spring/i, name: "Spiral Spring" },
  cover: { re: /\bcover\b/i, name: "Cover" }
};
const TR_ADD = [
  [T.lowerArm],
  [T.lowerArmGuide],
  [T.mainPawl],
  [T.subPawl1, T.subPawl2],
  [],
  [T.cam1],
  [T.cam2],
  [T.spacer],
  [],
  [T.dRatchet],
  [],
  [T.ringPlate],
  [T.spiralSpring],
  [T.cover],
  [],
  [],
  [],
  []
];
const TR_AT = TR_ADD.map((_, i) => TR_ADD.slice(0, i + 1).flat());
const PARTS_AT = [
  { zone: /seat\s*(slider|track)/i, byStep: [SS_1, SS_2, SS_3, SS_4, SS_4, SS_6, SS_7, SS_7] },
  { zone: /thin\s*recliner/i, byStep: TR_AT }
];
function stationPartRules(zone, process) {
  const z = PARTS_AT.find((o) => o.zone.test(zone ?? ""));
  const i = stationSeq(zone, process);
  if (!z || i === null) return null;
  return z.byStep[i] ?? null;
}
function compareStations(zone, a, b) {
  const sa = stationSeq(zone, a), sb = stationSeq(zone, b);
  if (sa !== null && sb !== null) return sa - sb || a.localeCompare(b);
  if (sa !== null) return -1;
  if (sb !== null) return 1;
  return a.localeCompare(b, void 0, { numeric: true });
}
const SCAN_ONLY_FROM = "2026-12-01";
const isTwoUaLine = (line) => /\b2\s*UA\b/i.test(String(line ?? ""));
function scanOnlyAt(zone, station, line) {
  const z = String(zone ?? "");
  if (/thin\s*recliner/i.test(z)) return false;
  if (isTwoUaLine(line)) return false;
  const from = /seat\s*(slider|track)/i.test(z) ? 2 : /recliner/i.test(z) ? 6 : null;
  if (from === null) return false;
  const seq = stationSeq(z, station);
  return seq !== null && seq >= from;
}
export {
  SCAN_ONLY_FROM,
  compareStations,
  isTwoUaLine,
  scanOnlyAt,
  stationPartRules,
  stationSeq
};

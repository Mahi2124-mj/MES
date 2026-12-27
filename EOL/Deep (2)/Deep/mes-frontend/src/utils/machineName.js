// utils/machineName.js — machine names as SHOWN on the SUPERVISOR wall and the
// MANAGEMENT dashboard (operator, 18-Nov-2026: "only machine name … machine
// number hai toh usko hata de").
//
// MES names follow the maintenance master as "MACHINE_NO (NAME)", with an
// optional station tag (maintenance-master naming rule, 16-Nov-2026):
//   "YNC_SS_08 (FINAL_INSPECTION)"            → "FINAL_INSPECTION"
//   "YHB_RC_01 (ROUND_REC_MAG_WELDING) ST#1"  → "ROUND_REC_MAG_WELDING ST#1"
//   "PIPE_BENDING_01 (L1_LP_02) KARAKURI"     → "PIPE_BENDING_01 KARAKURI"
//     (Karakuri keeps the old "NAME (NO)" order, operator 16-Nov)
// Any other text is returned unchanged.
//
// DISPLAY ONLY.  What is sent to the server (cycle comments, remarks, meeting
// videos, slips) keeps the full name, so stored data and look-ups never change.

const norm = (s) => String(s ?? "").toUpperCase().replace(/[^A-Z0-9]/g, "");
// one token of letters / digits / underscores ending in a digit: a machine no.
const looksLikeNo = (s) => /^[A-Z0-9]+(?:_[A-Z0-9]+)*_?$/i.test(s) && /\d_?$/.test(s);

export function machineOnly(name, machineNo) {
  const s = String(name ?? "").trim();
  const m = s.match(/^(\S+)\s*\(([^()]+)\)\s*(.*)$/);
  if (!m) return s;
  const head = m[1].trim(), inner = m[2].trim(), tail = m[3].trim();
  const no = norm(machineNo);
  let core;
  if (no && norm(head) === no) core = inner;
  else if (no && norm(inner) === no) core = head;
  else if (/^KARAKURI$/i.test(tail)) core = head;
  else if (looksLikeNo(head)) core = inner;
  else return s;
  return [core, tail].filter(Boolean).join(" ");
}

// Two machines with the same name on one line (BALL_GUIDE_INSERT on the seat
// slider lines, PIPE_BENDING on Loop Pipe) get " 1", " 2" … in machine order
// so their cards can still be told apart.  false = the bare name on both.
export const TWIN_NUMBERS = true;

// rows → the shown name of each row (same order).  nameOf / orderOf pick the
// name and the machine order; a row's machine_no (when the API sends it) makes
// the number match exact.
export function shownNames(rows, nameOf = (r) => r && r.machine_name, orderOf = (r) => r && r.machine_seq) {
  const list = Array.isArray(rows) ? rows : [];
  const base = list.map((r) => machineOnly(nameOf(r), r && (r.machine_no || r.machine_code)));
  if (!TWIN_NUMBERS) return base;
  const groups = new Map();
  base.forEach((b, i) => {
    const k = norm(b);
    if (!k) return;
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(i);
  });
  const out = base.slice();
  groups.forEach((ix) => {
    if (ix.length < 2) return;
    ix.slice()
      .sort((a, b) => (Number(orderOf(list[a])) || 0) - (Number(orderOf(list[b])) || 0)
                      || String(nameOf(list[a]) ?? "").localeCompare(String(nameOf(list[b]) ?? "")))
      .forEach((i, n) => { out[i] = `${base[i]} ${n + 1}`; });
  });
  return out;
}

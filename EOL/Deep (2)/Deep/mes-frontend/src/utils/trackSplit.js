// trackSplit.js — 2026-12-23 (operator: "ywd ss ke liye 2 track record sheet banegi OTR and INR … identification ke liye
// line name ke baad bracket me (OTR) and (INR) likh dena"): a line running two models (YWD_SS) has one Track Record
// Sheet per model.  Its Standard Data row carries split: ["OTR", "INR"] (cycle time / target / remark 1 = OTR,
// 2 = INR).  In a sheet's LINE NAME dropdown the OTR sheet keeps the line id and the INR sheet is "<id>:INR"; the
// sheet API takes ?part=INR, and the INR sheet's typed boxes and weekly signs are doc "track-record-inr".
export const TR_INR = "INR";

export const trKey = (lineId, part) =>
  (lineId === null || lineId === undefined || lineId === "" ? lineId : part === TR_INR ? `${lineId}:${TR_INR}` : lineId);

// "6:INR" -> { line_id: 6, part: "INR" }; "6" / 6 -> { line_id: 6, part: null }; "" -> { line_id: null, part: null }
export function trParse(key) {
  const m = /^(\d+)(?::(INR))?$/.exec(String(key ?? "").trim());
  return m ? { line_id: Number(m[1]), part: m[2] || null } : { line_id: Number(key) || null, part: null };
}

export const trPartQ = (part) => (part === TR_INR ? `&part=${TR_INR}` : "");

// Standard Data rows -> the sheet's dropdown rows: a two-model line gives two ("YWD_SS (OTR)", "YWD_SS (INR)"),
// each with its own cycle time / target / remark as a single pair
export function trSheetLines(rows) {
  const out = [];
  (rows || []).forEach(r => {
    const base = { line_id: r.line_id, line_name: r.line_name, zone_name: r.zone_name,
                   cycle_time: r.cycle_time ?? null, target: r.target ?? null,
                   cycle_time2: r.cycle_time2 ?? null, target2: r.target2 ?? null,
                   remark: r.remark ?? null, remark2: r.remark2 ?? null };
    if (!Array.isArray(r.split) || r.split.length !== 2) { out.push(base); return; }
    out.push({ ...base, line_name: `${r.line_name} (${r.split[0]})`, cycle_time2: null, target2: null, remark2: null });
    out.push({ ...base, line_id: trKey(r.line_id, TR_INR), line_name: `${r.line_name} (${r.split[1]})`,
               cycle_time: r.cycle_time2 ?? null, target: r.target2 ?? null, remark: r.remark2 ?? null,
               cycle_time2: null, target2: null, remark2: null });
  });
  return out;
}

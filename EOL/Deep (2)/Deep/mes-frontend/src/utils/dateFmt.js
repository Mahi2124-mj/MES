/**
 * dateFmt.js — 1-Dec-2026 (operator: "MES me jahaan bhi date hai wahaan sab jagah format
 * day, month, year kar de").  One way to show a date everywhere: DD-MM-YYYY (01-12-2026),
 * with the time as HH:MM or HH:MM:SS (24 h), the format the Hourly Sheet and CIN already use.
 *
 * Accepts a Date, a timestamp, "YYYY-MM-DD" (a calendar day: never shifted by the time
 * zone), "YYYY-MM-DDTHH:MM…" / "YYYY-MM-DD HH:MM…" (local time when no zone is given).
 * Anything it cannot read is returned as it came, so a bad value never blanks a cell.
 */
const pad = (n) => String(n).padStart(2, "0");
const DAY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

function toDate(v) {
  if (v instanceof Date) return isNaN(v) ? null : v;
  if (typeof v === "number") { const d = new Date(v); return isNaN(d) ? null : d; }
  if (typeof v !== "string" || !v.trim()) return null;
  const s = v.trim();
  const m = DAY_RE.exec(s);
  if (m) return new Date(+m[1], +m[2] - 1, +m[3]);
  const d = new Date(/^\d{4}-\d{2}-\d{2} \d/.test(s) ? s.replace(" ", "T") : s);
  return isNaN(d) ? null : d;
}

/** 01-12-2026 */
export function fmtDate(v) {
  if (v === null || v === undefined || v === "") return "";
  const d = toDate(v);
  return d ? `${pad(d.getDate())}-${pad(d.getMonth() + 1)}-${d.getFullYear()}` : String(v);
}

/** 01-12-2026 16:07 (sec: 01-12-2026 16:07:13) */
export function fmtDateTime(v, { sec = false } = {}) {
  if (v === null || v === undefined || v === "") return "";
  const d = toDate(v);
  if (!d) return String(v);
  return `${fmtDate(d)} ${pad(d.getHours())}:${pad(d.getMinutes())}${sec ? `:${pad(d.getSeconds())}` : ""}`;
}

/** "Loaded 2026-12-01 16:10:58" -> "Loaded 01-12-2026 16:10:58": dates written inside a text
 *  (never inside a path such as …/2026-12-01/Shift_1/…). */
export function dmyText(s) {
  if (typeof s !== "string") return s;
  return s
    // 2026-12-01T16:10:58 (no fraction / zone after it) -> 01-12-2026 16:10:58
    .replace(/(^|[^\w/-])(\d{4})-(\d{2})-(\d{2})T(\d{2}:\d{2}(?::\d{2})?)(?![\w.:+/-])/g,
             (_, pre, y, m, d, t) => `${pre}${d}-${m}-${y} ${t}`)
    .replace(/(^|[^\w/-])(\d{4})-(\d{2})-(\d{2})(?![\w/-]|-\d)/g, (_, pre, y, m, d) => `${pre}${d}-${m}-${y}`);
}
export const ISO_DAY_IN_TEXT = /(^|[^\w/-])\d{4}-\d{2}-\d{2}(?![\w/-]|-\d)|(^|[^\w/-])\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

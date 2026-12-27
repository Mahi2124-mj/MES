// 18-Dec-2026 (operator): a person's NAME on every sheet, never the login's code.
// Two people may share a name; the second login becomes "Name (code)" (routers/leaders.py).
// Logins and the dropdowns that pick a person keep the code; a printed sheet shows "Name".
// Same rule as the API's sheet_names.sheet_name().
export const sheetName = (s) => {
  const x = String(s ?? "").trim();
  return x.replace(/\s*\([^()]*\d[^()]*\)\s*$/, "") || x;
};

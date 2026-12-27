// 2026-12-18 (operator: "final process and baki sab process par ideal ct se jyada hote hi wo cycle red show ho jata
// hai, toh inme ek tolerance add kar de 0.1 sec ka … ideal ct se 0.1 sec jyada tak agar ct jaye toh green hi rahe,
// uske baad red"; answers: the colours AND the over-target counts, "aaj se").  One rule for every CT graph, dot,
// label and over-target count: a cycle is over target (red) only when its CT is more than ideal + 0.1 s.
// Production days before 18-12-2026 keep the exact ideal, as the API counts do (routers/model_timeline.over_sql).
export const CT_TOL = 0.1;
export const CT_TOL_FROM = "2026-12-18";
const EPS = 1e-6;

// day = the cycle's production date (record_date "YYYY-MM-DD…"); none known = a live cycle (today's rule)
export const ctTol = (day) => (day && String(day).slice(0, 10) < CT_TOL_FROM ? 0 : CT_TOL);

// the highest CT that is still green
export const ctLimit = (ideal, day) => Number(ideal) + ctTol(day);

// over target = red
export const isOverCt = (ct, ideal, day) =>
  ct != null && ct !== "" && Number(ct) > ctLimit(ideal, day) + (ctTol(day) ? EPS : 0);

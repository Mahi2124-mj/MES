// Ported from the Red Bin portal (src/components/erp-name.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
import { rbFetch } from "./rbShim";
import { useEffect, useState } from "react";
import { findErp, sameAsErp } from "./lib/erp-name-keys";
let mapPromise = null;
let mapValue = null;
function loadMap() {
  if (!mapPromise) {
    mapPromise = rbFetch("/api/erp-names").then((r) => r.ok ? r.json() : {}).catch(() => ({})).then((m) => {
      mapValue = m;
      return m;
    });
  }
  return mapPromise;
}
function useErpMap() {
  const [map, setMap] = useState(mapValue);
  useEffect(() => {
    if (!mapValue) loadMap().then(setMap);
  }, []);
  return map;
}
const ERP_CHIP = "inline rounded px-1.5 py-px font-bold text-black bg-[#D9F2D0] border border-[#9FD38A] [box-decoration-break:clone] [-webkit-box-decoration-break:clone]";
function ErpChip({ name, code }) {
  return <span className={ERP_CHIP} title="Name and code as in the ERP">{name}{code ? ` \xB7 ${code}` : ""}</span>;
}
function ErpName({ name, code, className }) {
  const map = useErpMap();
  const text = String(name ?? "").trim();
  const e = findErp(map, text, code);
  if (!e) return <span className={className}>{text || code || ""}</span>;
  if (!text || sameAsErp(text, e[0])) return <span className={className}><ErpChip name={e[0]} code={e[1]} /></span>;
  return <span className={className}>{text} / <ErpChip name={e[0]} code={e[1]} /></span>;
}
function erpText(map, name, code) {
  const text = String(name ?? "").trim();
  const e = findErp(map, text, code);
  if (!e) return text || code || "";
  return !text || sameAsErp(text, e[0]) ? `${e[0]} \xB7 ${e[1]}` : `${text} / ${e[0]} \xB7 ${e[1]}`;
}
function ErpStack({ name, code, children }) {
  const map = useErpMap();
  const e = findErp(map, name, code);
  return <div className="min-w-0 leading-snug">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
        {
    /* 2-Dec-2026 (user): the child part name is the big one; ERP name + codes small, one line, one font. */
  }
        <span className="text-[16px] lg:text-[17px] font-bold text-slate-900">{name}</span>
        {children}
      </div>
      {e ? <div className="mt-0.5 text-[11.5px] leading-tight text-slate-600" title="Name and part numbers as in the ERP">
          <span className="rounded bg-[#D9F2D0] px-1 font-semibold text-slate-800">{e[0]}</span>
          {" \xB7 "}New {e[1]}{e[2] ? <> · Old {e[2]}</> : null}{e[3] ? <> · Supplier <b className="font-semibold text-slate-800">{e[3]}</b></> : null}
        </div> : map ? <div className="mt-0.5 text-[11.5px] font-medium text-amber-700">Not linked to ERP yet — pick the ERP part if a list is shown</div> : null}
    </div>;
}
export {
  ERP_CHIP,
  ErpChip,
  ErpStack,
  ErpName as default,
  erpText,
  useErpMap
};

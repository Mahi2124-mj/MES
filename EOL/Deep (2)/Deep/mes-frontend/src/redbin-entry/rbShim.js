// Red Bin Entry (16-12-2026): what the ported Red Bin form needs from Next.js and the portal, in MES terms.
// Hand-written (not ported). The form's own files come from port.py.
import { createContext, useContext } from "react";

// Power Cut and Child Part entry pages are not in MES yet: their links stay hidden.
export const RB_EXTRA_LINKS = false;

// router.refresh() (after "+ Add model") reloads the masters on the MES page.
export const RbCtx = createContext({ refresh: () => {} });
export function useRouter() {
  const c = useContext(RbCtx);
  return { refresh: () => c.refresh?.(), push: () => {}, replace: () => {}, back: () => window.history.back() };
}

// The MES login token and the person entering (name, employee code, work zone) go with every call.
let auth = { token: null, name: "", code: "", zone: "" };
export function setRbAuth(a) { auth = { ...auth, ...a }; }

// The portal's /api/... calls go to the MES-API proxy, which forwards an allow-listed set to the portal.
export function rbFetch(input, init = {}) {
  const url = typeof input === "string" ? input : "";
  if (!url.startsWith("/api/")) return fetch(input, init);
  const headers = new Headers(init.headers || {});
  if (auth.token) headers.set("Authorization", `Bearer ${auth.token}`);
  headers.set("X-RB-Emp", encodeURIComponent(JSON.stringify({ name: auth.name, code: auth.code, zone: auth.zone })));
  return fetch("/api/redbin-entry/rb/" + url.slice(5), { ...init, headers });
}

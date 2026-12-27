// 2026-12-21 — two plants, Bawal 1 and Bawal 2 (server: plant_scope.py).
// The login decides the plant; admin / plant head pick one in the side menu.  The pick is kept in localStorage
// ("mes_plant") and sent as X-MES-Plant on every /api request (fetch wrapper below, so pages that call fetch()
// directly send it too).  A TV page opened as …?plant=2 keeps that plant (no login there).  Without a pick no
// header is sent and every page works exactly as before.  The server ignores the header for other logins.
const KEY = "mes_plant";

export function getPlant() {
  try { return localStorage.getItem(KEY) || ""; } catch { return ""; }
}

export function setPlant(id) {
  try {
    if (id) localStorage.setItem(KEY, String(id));
    else localStorage.removeItem(KEY);
  } catch { /* ignore */ }
}

function isApi(url) {
  if (!url) return false;
  if (url.startsWith("/api")) return true;
  try { const u = new URL(url, window.location.href); return u.origin === window.location.origin && u.pathname.startsWith("/api"); }
  catch { return false; }
}

export function installPlantHeader() {
  try {
    const p = new URLSearchParams(window.location.search).get("plant");
    if (p && /^\d+$/.test(p)) setPlant(p);
  } catch { /* ignore */ }
  if (window.__mesPlantFetch) return;
  window.__mesPlantFetch = true;
  const orig = window.fetch.bind(window);
  window.fetch = function (input, init) {
    try {
      const p = getPlant();
      if (p) {
        const url = typeof input === "string" ? input : (input && input.url) || String(input || "");
        if (isApi(url)) {
          if (typeof Request !== "undefined" && input instanceof Request) {
            if (!input.headers.has("X-MES-Plant")) {
              const h = new Headers(input.headers); h.set("X-MES-Plant", p);
              input = new Request(input, { headers: h });
            }
          } else {
            const h = new Headers((init && init.headers) || {});
            if (!h.has("X-MES-Plant")) h.set("X-MES-Plant", p);
            init = { ...(init || {}), headers: h };
          }
        }
      }
    } catch { /* never block a request */ }
    return orig(input, init);
  };
}

// utils/deleteGuard.js — 2026-11-20 (operator): "koi bhi file ya sheet delete
// karne par password mangna chahiye and password setting option setting page
// me de dena".
//
// The MES-API refuses every DELETE /api/... without the delete password while an
// admin has set one (routers/delete_guard.py, Settings → Delete password).  This
// wraps window.fetch ONCE for the whole app, so every delete button — the api
// client and the pages' own fetch calls alike — asks for it the same way:
//   1. the request goes out as it is (with a password typed in the last minute);
//   2. a 403 that says {delete_password: "required" | "wrong"} opens the prompt;
//   3. the same request is sent again with the password (up to 3 tries).
// Cancel answers the page with "Delete cancelled"; nothing is deleted.  A password
// is kept for one minute so a save that removes several rows asks only once.
// Removing an operator from the Shift Allocation pool is not a file or sheet and
// is never asked (same list as the server).
const KEEP_MS = 60000;
const EXEMPT = /^\/api\/(manpower\/punches|cms-sync\/)/;
let kept = { pw: "", at: 0 };
let asking = null;

const btn = (bg, fg, bd) =>
  `padding:8px 16px;border-radius:8px;border:1px solid ${bd};background:${bg};color:${fg};` +
  "font-size:14px;font-weight:700;cursor:pointer;font-family:Barlow,'Segoe UI',Roboto,Arial,sans-serif";

function ask(message) {
  if (asking) return asking;                    // deletes fired together share one prompt
  asking = new Promise((resolve) => {
    const ov = document.createElement("div");
    ov.setAttribute("role", "dialog");
    ov.setAttribute("aria-modal", "true");
    ov.style.cssText = "position:fixed;inset:0;background:rgba(15,23,42,.55);z-index:2147483000;" +
                       "display:flex;align-items:center;justify-content:center;padding:16px";
    ov.innerHTML =
      '<form style="background:#fff;border-radius:12px;padding:20px 22px;width:min(360px,100%);' +
      'box-shadow:0 20px 60px rgba(0,0,0,.35);font-family:Barlow,\'Segoe UI\',Roboto,Arial,sans-serif;box-sizing:border-box">' +
      '<div style="font-size:16px;font-weight:800;color:#0f172a;margin-bottom:6px">Delete password</div>' +
      '<div data-m style="font-size:13px;color:#475569;margin-bottom:12px"></div>' +
      '<input type="password" autocomplete="new-password" aria-label="Delete password" ' +
      'style="width:100%;box-sizing:border-box;padding:9px 11px;font-size:15px;border:1.5px solid #cbd5e1;' +
      'border-radius:8px;outline:none;font-family:inherit" />' +
      '<div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">' +
      `<button type="button" data-c style="${btn("#fff", "#334155", "#cbd5e1")}">Cancel</button>` +
      `<button type="submit" style="${btn("#c30010", "#fff", "#c30010")}">Delete</button>` +
      "</div></form>";
    const form = ov.querySelector("form");
    const inp = ov.querySelector("input");
    const m = ov.querySelector("[data-m]");
    m.textContent = message;
    if (/wrong/i.test(message)) m.style.color = "#b91c1c";
    const done = (v) => { document.removeEventListener("keydown", onKey, true); ov.remove(); resolve(v); };
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); done(null); } };
    form.addEventListener("submit", (e) => { e.preventDefault(); if (inp.value) done(inp.value); });
    ov.querySelector("[data-c]").addEventListener("click", () => done(null));
    ov.addEventListener("mousedown", (e) => { if (e.target === ov) done(null); });
    document.addEventListener("keydown", onKey, true);
    document.body.appendChild(ov);
    setTimeout(() => inp.focus(), 0);
  }).finally(() => { asking = null; });
  return asking;
}

const answer = (status, detail) =>
  new Response(JSON.stringify({ detail }), { status, headers: { "Content-Type": "application/json" } });

export function installDeleteGuard() {
  if (typeof window === "undefined" || window.__mesDeleteGuard) return;
  window.__mesDeleteGuard = true;
  const real = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    const isReq = typeof Request !== "undefined" && input instanceof Request;
    const method = String((init && init.method) || (isReq ? input.method : "GET")).toUpperCase();
    if (method !== "DELETE") return real(input, init);
    let url;
    try { url = new URL(isReq ? input.url : String(input), window.location.href); }
    catch { return real(input, init); }
    if (url.origin !== window.location.origin || !url.pathname.startsWith("/api/") || EXEMPT.test(url.pathname))
      return real(input, init);
    const send = (pw) => {
      const h = new Headers((init && init.headers) || (isReq ? input.headers : undefined));
      if (pw) h.set("X-Delete-Password", encodeURIComponent(pw));
      return real(isReq ? input.clone() : input, { ...(init || {}), method: "DELETE", headers: h });
    };
    let pw = Date.now() - kept.at < KEEP_MS ? kept.pw : "";
    let res = await send(pw);
    for (let tries = 0; res.status === 403 || res.status === 429; tries++) {
      let why = "";
      try { why = (await res.clone().json()).delete_password || ""; } catch { /* not ours */ }
      if (!why) return res;                       // a 403 about something else
      kept = { pw: "", at: 0 };
      if (why === "locked" || tries >= 3) return res;
      const typed = await ask(why === "wrong" ? "Wrong password - try again."
                                              : "Enter the delete password to delete this.");
      if (typed == null) return answer(403, "Delete cancelled");
      pw = typed;
      res = await send(pw);
    }
    if (res.ok && pw) kept = { pw, at: Date.now() };
    return res;
  };
}

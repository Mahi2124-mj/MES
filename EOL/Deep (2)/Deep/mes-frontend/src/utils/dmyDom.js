/**
 * dmyDom.js — 1-Dec-2026 (operator: "MES me jahaan bhi date hai wahaan sab jagah format
 * day, month, year kar de").  Safety net for dates the pages print exactly as the server
 * sends them ("2026-12-01", "Loaded 2026-12-01 16:10:58", drop-down options, table cells,
 * chart labels drawn as SVG text): every text on screen shows them as DD-MM-YYYY.
 *
 * Only the text the user SEES changes (text nodes); values, links, inputs, what is sent
 * to the server and file paths (…/2026-12-01/Shift_1/…) are untouched.  React keeps
 * working: when it rewrites a text, the observer turns the new text round again.
 * Not on the live wall / management views (they are left exactly as they are).
 */
import { dmyText, ISO_DAY_IN_TEXT } from "./dateFmt";

const SKIP_PATH = /\/(MANAGEMENT|SUPERVISOR)(\/|$)|^\/(fullscreen|ywd-fullscreen|submachine-fullscreen|control-board-view|thin-rec|wallboard)(\/|$)/i;
const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "TEXTAREA", "INPUT", "CODE", "PRE", "NOSCRIPT"]);

function fix(t) {
  const v = t.nodeValue;
  if (!v || v.length < 10 || !ISO_DAY_IN_TEXT.test(v)) return;
  const p = t.parentNode;
  if (!p || SKIP_TAGS.has(p.nodeName) || (p.closest && p.closest("[contenteditable=''],[contenteditable='true'],[data-raw-date]"))) return;
  const n = dmyText(v);
  if (n !== v) t.nodeValue = n;
}

function walk(root) {
  if (root.nodeType === 3) { fix(root); return; }
  if (root.nodeType !== 1 || SKIP_TAGS.has(root.nodeName)) return;
  const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.nodeType === 1
      ? (SKIP_TAGS.has(n.nodeName) || n.isContentEditable || (n.hasAttribute && n.hasAttribute("data-raw-date")) ? 2 : 3)  // 2 reject subtree, 3 skip element itself
      : 1),
  });
  for (let n = w.nextNode(); n; n = w.nextNode()) fix(n);
}

export function installDmyDom() {
  if (typeof window === "undefined" || window.__mesDmyDom || typeof MutationObserver !== "function") return;
  window.__mesDmyDom = true;
  const mo = new MutationObserver((recs) => {
    if (SKIP_PATH.test(window.location.pathname)) return;
    for (const r of recs) {
      if (r.type === "characterData") fix(r.target);
      else for (const n of r.addedNodes) walk(n);
    }
  });
  const start = () => {
    mo.observe(document.body, { childList: true, subtree: true, characterData: true });
    if (!SKIP_PATH.test(window.location.pathname)) walk(document.body);
  };
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start, { once: true });
}

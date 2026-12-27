// utils/cbPdf.js — save a page snapshot as a one-page PDF (2026-11-12).
//
// Moved out of pages/ControlBoard.jsx (6-Nov "Save PDF") so the Line Rejection
// report and Historical Data can use it too.  The HTML is drawn in a hidden
// frame that cannot run scripts (sandbox allow-same-origin only) and turned
// into one A3-scaled page by control-board-docs/cb-pdf-render.js (html2canvas +
// jsPDF).  The Android app's WebView cannot save a file the page makes, so
// there the PDF is uploaded to /api/control-board/pdf and its 10-minute link
// opened, and the phone's browser saves it to Downloads.
import { getApkInfo } from "../api/appVersion";

export const DOC_BASE = "/control-board-docs/";
let renderLib = null;
// serve_prod lets browsers keep scripts for an hour: fetch it fresh once per page load
const RENDER_V = Date.now().toString(36);
export function loadRender() {
  if (window.cbPdf) return Promise.resolve();
  if (!renderLib) {
    renderLib = new Promise((res, rej) => {
      const s = document.createElement("script");
      s.src = `${DOC_BASE}cb-pdf-render.js?v=${RENDER_V}`; s.onload = res;
      s.onerror = () => { renderLib = null; rej(new Error("could not load the PDF tool")); };
      document.head.appendChild(s);
    });
  }
  return renderLib;
}
export async function snapshotPdf(html, title) {
  await loadRender();
  const fr = document.createElement("iframe");
  fr.setAttribute("sandbox", "allow-same-origin");
  fr.setAttribute("aria-hidden", "true");
  fr.style.cssText = "position:fixed;left:-30000px;top:0;width:2000px;height:3000px;border:0;";
  const loaded = new Promise((res) => { fr.onload = res; });
  fr.srcdoc = html;
  document.body.appendChild(fr);
  try {
    await loaded;
    // images (logo, signatures) must be drawn before the snapshot
    await Promise.all([...fr.contentDocument.images].map(im => (im.complete ? null
      : new Promise(r => { im.onload = r; im.onerror = r; setTimeout(r, 4000); }))));
    return await window.cbPdf.render(fr.contentDocument, title);
  } finally { fr.remove(); }
}
// 2026-12-22 — several sheets in ONE PDF, one sheet per page, every page the same width (Old Breakdown Slip +
// its retro check; operator "dono ek sath honi chahiye").  Each html is drawn like snapshotPdf (hidden script-less
// frame, html2canvas on its .sheet) and put on a page pageW mm wide, as tall as the sheet needs.
function loadScript(src) {
  return new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = src; s.onload = res; s.onerror = () => rej(new Error("could not load the PDF tool"));
    document.head.appendChild(s);
  });
}
async function drawSheet(html) {
  const fr = document.createElement("iframe");
  fr.setAttribute("sandbox", "allow-same-origin");
  fr.setAttribute("aria-hidden", "true");
  fr.style.cssText = "position:fixed;left:-30000px;top:0;width:2000px;height:3000px;border:0;";
  const loaded = new Promise((res) => { fr.onload = res; });
  fr.srcdoc = html;
  document.body.appendChild(fr);
  try {
    await loaded;
    const doc = fr.contentDocument;
    await Promise.all([...doc.images].map(im => (im.complete ? null
      : new Promise(r => { im.onload = r; im.onerror = r; setTimeout(r, 4000); }))));
    const el = doc.querySelector(".sheet") || doc.body;
    const w = el.scrollWidth, h = el.scrollHeight;
    const scale = Math.max(1, Math.min(2, 4000 / Math.max(w, h)));
    return await window.html2canvas(el, { scale, backgroundColor: "#ffffff", logging: false, useCORS: true,
      width: w, height: h, windowWidth: w + 40, windowHeight: h + 40, scrollX: 0, scrollY: 0 });
  } finally { fr.remove(); }
}
export async function snapshotPdfPages(htmls, title, pageW = 297) {
  if (!window.html2canvas) await loadScript("/html2canvas.min.js");
  if (!window.jspdf) await loadScript("/jspdf.umd.min.js");
  let pdf = null;
  for (const html of htmls) {
    const cv = await drawSheet(html);
    const pw = pageW, ph = Math.round((cv.height * pageW / cv.width) * 10) / 10;
    const o = pw >= ph ? "landscape" : "portrait";
    if (!pdf) {
      pdf = new window.jspdf.jsPDF({ orientation: o, unit: "mm", format: [pw, ph], compress: true });
      pdf.setProperties({ title: title || "MES", creator: "TBDI MES" });
    } else {
      pdf.addPage([pw, ph], o);
    }
    pdf.addImage(cv.toDataURL("image/jpeg", 0.92), "JPEG", 0, 0, pw, ph);
  }
  return pdf.output("arraybuffer");
}
export const safeName = (s) => String(s || "").replace(/[\\/:*?"<>|]+/g, "-").replace(/\s+/g, " ").trim();
export function saveFile(buf, name) {
  const url = URL.createObjectURL(new Blob([buf], { type: "application/pdf" }));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.style.display = "none";
  document.body.appendChild(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 4000);
}
export async function appDownload(buf, name, token) {
  const r = await fetch(`/api/control-board/pdf?name=${encodeURIComponent(name)}`, {
    method: "POST", body: buf,
    headers: { "Content-Type": "application/pdf", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  if (!r.ok) throw new Error(r.status === 404 ? "available after the next MES-API restart" : `upload failed (${r.status})`);
  const { url } = await r.json();
  const a = document.createElement("a");
  a.href = url; a.style.display = "none";
  document.body.appendChild(a); a.click();
  setTimeout(() => a.remove(), 3000);
}
export const inWebViewApp = () => {
  try { getApkInfo(); return sessionStorage.getItem("tbdi_src") === "capacitor"; } catch { return false; }
};
// render + save (browser) or upload + open (app); resolves to the note to show
export async function savePdfFile(html, name, token) {
  let file = safeName(name);
  if (!file.toLowerCase().endsWith(".pdf")) file += ".pdf";
  const buf = await snapshotPdf(html, file.replace(/\.pdf$/i, ""));
  if (inWebViewApp()) {
    await appDownload(buf, file, token);
    return "PDF opened in the browser — saved to Downloads";
  }
  saveFile(buf, file);
  return `Saved ${file}`;
}
// as savePdfFile, several sheets = several pages of one PDF (snapshotPdfPages)
export async function savePdfPages(htmls, name, token) {
  let file = safeName(name);
  if (!file.toLowerCase().endsWith(".pdf")) file += ".pdf";
  const buf = await snapshotPdfPages(htmls, file.replace(/\.pdf$/i, ""));
  if (inWebViewApp()) {
    await appDownload(buf, file, token);
    return "PDF opened in the browser — saved to Downloads";
  }
  saveFile(buf, file);
  return `Saved ${file}`;
}

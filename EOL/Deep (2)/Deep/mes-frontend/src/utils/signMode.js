// 2026-12-16 (operator: "browser me jis bhi sheet par signature box hai uski jagah approve button ana chahiye, signature
// box only lan app and android apk me rahe"): in a browser a sheet's sign box is a ✓ Approve button (the sheet's approver
// only; the box gets the login's saved signature, else its name); the LAN app and the Android app keep the drawing pad.
import { getApkInfo } from "../api/appVersion";

export function approveMode() {
  try {
    const a = getApkInfo();
    if (a.isApk || a.isLan) return false;
    if (document.documentElement.classList.contains("mes-lan")) return false;
    return true;
  } catch {
    return false;
  }
}

// Ported from the Red Bin portal (src/components/zone-glyph.tsx) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
const PHOTOS = [
  { match: /seat\s*slider/i, src: "/rb/zones/seat-slider.webp?v=5", alt: "Seat slider rail", ratio: 900 / 126, cut: true },
  // Thin Recliner (the round recliner) has its own master photo (user, 2026-10-13). Listed BEFORE
  // Recliner: its name contains "recliner" too, and the first match wins.
  { match: /thin\s*recliner|round\s*recliner/i, src: "/rb/zones/thin-recliner.webp?v=5", alt: "Thin (round) recliner", ratio: 373 / 351, cut: true },
  { match: /recliner/i, src: "/rb/zones/recliner.webp?v=5", alt: "Recliner mechanism", ratio: 568 / 439, cut: true },
  { match: /loop\s*pipe/i, src: "/rb/zones/loop-pipe.webp?v=5", alt: "Loop pipe", ratio: 678 / 252, cut: true },
  { match: /sub\s*assembly/i, src: "/rb/zones/sub-assembly.webp?v=5", alt: "Sub assembly rail", ratio: 570 / 69, cut: true },
  { match: /press\s*shop/i, src: "/rb/zones/press-shop.webp?v=5", alt: "Press shop rail", ratio: 573 / 64, cut: true },
  // Gear Lifter's own part — the toothed sector (photo from the user, 2026-10-06). Until then
  // this zone had only a drawn gear icon.
  { match: /gear\s*lifter/i, src: "/rb/zones/gear-lifter.webp?v=5", alt: "Gear lifter sector", ratio: 512 / 333, cut: true }
];
function photoFor(zoneName) {
  return PHOTOS.find((p) => p.match.test(zoneName)) ?? null;
}
function zoneHasPhoto(zoneName) {
  return !!photoFor(zoneName);
}
function DrawnGlyph({ name, size }) {
  const n = name.toLowerCase();
  const p = (d) => <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >{d}</svg>;
  if (n.includes("recliner")) return p(<><path d="M5 20v-6a3 3 0 0 1 3-3h4" /><path d="M12 11V6a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v8" /><path d="M5 20h14" /></>);
  if (n.includes("loop")) return p(<><circle cx="12" cy="12" r="7" /><circle cx="12" cy="12" r="3" /></>);
  if (n.includes("sub")) return p(<><rect x="3" y="3" width="8" height="8" rx="1" /><rect x="13" y="13" width="8" height="8" rx="1" /><path d="M11 7h4a2 2 0 0 1 2 2v4" /></>);
  if (n.includes("gear")) return p(<><circle cx="12" cy="12" r="3.2" /><path d="M12 3v3m0 12v3M3 12h3m12 0h3M5.6 5.6l2.1 2.1m8.6 8.6 2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1" /></>);
  if (n.includes("press")) return p(<><path d="M4 20h16" /><rect x="6" y="3" width="12" height="5" rx="1" /><path d="M12 8v5m-4 7v-4a4 4 0 0 1 8 0v4" /></>);
  if (n.includes("nut")) return p(<><path d="M12 3 20 7.5v9L12 21 4 16.5v-9Z" /><circle cx="12" cy="12" r="3" /></>);
  return p(<><rect x="3" y="3" width="18" height="18" rx="2" /></>);
}
function ZoneGlyph({
  zoneName,
  size = 34,
  wide = false,
  fill = false,
  className = "",
  rounded = 9
}) {
  void wide;
  const photo = photoFor(zoneName);
  if (photo) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={photo.src}
        alt={photo.alt}
        className={`${fill ? "w-full" : "shrink-0"} object-contain ${className}`}
        style={{
          width: fill ? void 0 : Math.round(size * photo.ratio),
          height: size,
          borderRadius: photo.cut ? rounded : Math.max(rounded, 4),
          ...photo.cut ? {} : { boxShadow: "0 0 0 1px rgba(100,116,139,.28)" }
        }}
      />
    );
  }
  if (fill) return null;
  return <span className={`grid place-items-center shrink-0 ${className}`} style={{ width: size, height: size }}>
      <DrawnGlyph name={zoneName} size={Math.round(size * 0.56)} />
    </span>;
}
export {
  ZoneGlyph as default,
  zoneHasPhoto
};

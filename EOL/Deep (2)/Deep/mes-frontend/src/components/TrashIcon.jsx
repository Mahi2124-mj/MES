// 2026-11-26 — one trash icon for every delete button (it replaced the 🗑 emoji, whose colour
// cannot be changed).  It draws in currentColor, so a [data-delete] button shows it in #c30010.
export default function TrashIcon({ size = "1em", style }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"
         style={{ verticalAlign: "-0.125em", flexShrink: 0, ...style }}>
      <path d="M3 6h18" /><path d="M8 6V4h8v2" /><path d="M19 6l-1 14H6L5 6" />
      <path d="M10 11v6" /><path d="M14 11v6" />
    </svg>
  );
}

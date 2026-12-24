import { useId } from "react";

/* The same drawing as public/favicon.svg: a comet whose tail is a rising chart
 * line, on a tile with its own background. Each rendered copy has its own
 * gradient ids: with shared ones, only the first copy in the page (the hidden
 * phone top bar) owned them and the visible desktop one lost its colours. */
export default function Logo({ size = 28 }: { size?: number }) {
  const id = "logo-" + useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" fill="none" aria-hidden>
      <defs>
        <linearGradient id={`${id}-tail`} x1="9" y1="50" x2="46" y2="19" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#7aa7ff" stopOpacity="0.25" />
          <stop offset="0.5" stopColor="#c06bff" />
          <stop offset="1" stopColor="#ff7eb3" />
        </linearGradient>
        <radialGradient id={`${id}-head`} cx="46" cy="19" r="8.5" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#fff6ea" />
          <stop offset="0.55" stopColor="#ffd29a" />
          <stop offset="1" stopColor="#ff7eb3" />
        </radialGradient>
        <linearGradient id={`${id}-edge`} x1="0" y1="64" x2="64" y2="0" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#7aa7ff" stopOpacity="0.5" />
          <stop offset="1" stopColor="#ff7eb3" stopOpacity="0.6" />
        </linearGradient>
      </defs>
      <rect x="1" y="1" width="62" height="62" rx="15" fill="#0d0a16" stroke={`url(#${id}-edge)`} strokeWidth="1.5" />
      <path
        d="M11 49 L23 36 L32 42 L46 19"
        stroke={`url(#${id}-tail)`}
        strokeWidth="5.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="46" cy="19" r="8.5" fill={`url(#${id}-head)`} />
    </svg>
  );
}

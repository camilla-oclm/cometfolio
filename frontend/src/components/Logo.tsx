import { useId } from "react";

/** The whole shard, and the lit half that lies on it. */
export const SHARD = "M53 11 L46.5 36.5 L10 54 L27.5 17.5 Z";
export const SHARD_LIT = "M53 11 L10 54 L27.5 17.5 Z";

/* The same drawing as public/favicon.svg: a comet cut like a gem, on a tile
 * with its own background. Each rendered copy has its own gradient ids: with
 * shared ones, only the first copy in the page (the hidden phone top bar)
 * owned them and the visible desktop one lost its colours. */
export default function Logo({ size = 28 }: { size?: number }) {
  const id = "logo-" + useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" fill="none" aria-hidden>
      <defs>
        <linearGradient id={`${id}-lit`} x1="10" y1="54" x2="40" y2="20" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#163741" />
          <stop offset="0.6" stopColor="#c9eefa" />
          <stop offset="1" stopColor="#ffffff" />
        </linearGradient>
        <linearGradient id={`${id}-shade`} x1="10" y1="54" x2="46" y2="30" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#122f39" />
          <stop offset="0.7" stopColor="#2fb4de" />
        </linearGradient>
      </defs>
      <rect x="1" y="1" width="62" height="62" rx="7" fill="#0d0d0d" stroke="#2b3a40" strokeWidth="1.5" />
      <path d={SHARD} fill={`url(#${id}-shade)`} />
      <path d={SHARD_LIT} fill={`url(#${id}-lit)`} />
    </svg>
  );
}

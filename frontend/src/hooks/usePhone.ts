import { useSyncExternalStore } from "react";

/** The width below which the app uses its phone layout. Keep it in step with
 * the `max-width: 800px` media queries in the stylesheets. */
const PHONE = "(max-width: 800px)";

const query = () => globalThis.matchMedia?.(PHONE) ?? null;

function subscribe(onChange: () => void) {
  const mq = query();
  mq?.addEventListener("change", onChange);
  return () => mq?.removeEventListener("change", onChange);
}

/** True while the phone layout is on; follows a rotation. For the few things
 * CSS cannot do (a chart's option, a heading that becomes a button). */
export default function usePhone(): boolean {
  return useSyncExternalStore(subscribe, () => query()?.matches ?? false, () => false);
}

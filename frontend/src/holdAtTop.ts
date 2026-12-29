/** How long a page may still be filling in above the panel it opened on. */
const SETTLE_MS = 4000;
const TOUCHES = ["wheel", "touchstart", "pointerdown", "keydown"] as const;

/** Brings a panel to the top of the window and keeps it there while the
 * parts above it are still loading and pushing it down. The reader's first
 * scroll, tap or key ends it. Returns what stops it early. */
export function holdAtTop(panel: HTMLElement): () => void {
  const align = () => panel.scrollIntoView?.({ block: "start" });
  align();
  if (typeof ResizeObserver === "undefined") return () => {};
  const watch = new ResizeObserver(align);
  const stop = () => {
    watch.disconnect();
    clearTimeout(timer);
    TOUCHES.forEach((t) => window.removeEventListener(t, stop));
  };
  const timer = setTimeout(stop, SETTLE_MS);
  watch.observe(document.body);
  TOUCHES.forEach((t) => window.addEventListener(t, stop, { passive: true }));
  return stop;
}

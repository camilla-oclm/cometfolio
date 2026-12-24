/** Fade the right edge of any table that scrolls sideways (2026-11-14 review
 * C1: nothing used to say the table goes on). One listener for the whole app:
 * it keeps a `fade-r` class on each `.table-wrap` while there is more to the
 * right; the CSS draws the fade. */

/** More to the right than is on screen (a rounding pixel is not a scroll). */
export function fadesRight(scrollLeft: number, scrollWidth: number, clientWidth: number): boolean {
  const max = scrollWidth - clientWidth;
  return max > 1 && scrollLeft < max - 1;
}

function update(el: HTMLElement) {
  el.classList.toggle("fade-r", fadesRight(el.scrollLeft, el.scrollWidth, el.clientWidth));
}

function updateAll(doc: Document) {
  doc.querySelectorAll<HTMLElement>(".table-wrap").forEach(update);
}

/** Start watching; returns the clean-up. */
export function installTableFade(doc: Document = document): () => void {
  let frame = 0;
  const later = () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      updateAll(doc);
    });
  };
  const onScroll = (e: Event) => {
    const t = e.target;
    if (t instanceof HTMLElement && t.classList.contains("table-wrap")) update(t);
  };
  doc.addEventListener("scroll", onScroll, true);
  doc.addEventListener("toggle", later, true);
  window.addEventListener("resize", later);
  const mo = new MutationObserver(later);
  mo.observe(doc.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["open"] });
  later();
  return () => {
    doc.removeEventListener("scroll", onScroll, true);
    doc.removeEventListener("toggle", later, true);
    window.removeEventListener("resize", later);
    mo.disconnect();
    if (frame) cancelAnimationFrame(frame);
  };
}

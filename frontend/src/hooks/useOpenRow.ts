import { useLayoutEffect, useRef, useState } from "react";

/** The one open row of a table. Opening a row closes the other one; when that
 * was above, everything under it moves up. The pressed row is put back where
 * it was, so it stays under the pointer. */
export default function useOpenRow<K extends string | number>() {
  const [open, setOpen] = useState<K | null>(null);
  const pressed = useRef<{ row: Element; top: number } | null>(null);
  useLayoutEffect(() => {
    const was = pressed.current;
    pressed.current = null;
    if (!was) return;
    const moved = was.row.getBoundingClientRect().top - was.top;
    if (moved !== 0) window.scrollBy(0, moved);
  }, [open]);
  /** Opens a closed row, closes the open one. Says whether it is open now. */
  const toggle = (key: K, row: Element): boolean => {
    const opens = open !== key;
    pressed.current = { row, top: row.getBoundingClientRect().top };
    setOpen(opens ? key : null);
    return opens;
  };
  return { open, toggle };
}

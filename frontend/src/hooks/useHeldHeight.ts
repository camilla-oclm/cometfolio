import { RefObject, useEffect, useMemo, useRef } from "react";
import usePhone from "./usePhone";

/** How tall each Dashboard box was when it last had its data. */
type Store = Pick<Storage, "getItem" | "setItem"> | null;

const KEY = "portfolio.heights";

function read(storage: Store): Record<string, number> {
  try {
    const got = JSON.parse(storage?.getItem(KEY) ?? "{}");
    return got !== null && typeof got === "object" && !Array.isArray(got) ? got : {};
  } catch {
    return {}; // storage blocked, or something else wrote there
  }
}

/** The height in px, 0 for a box that was not there, null when never seen. */
export function readHeight(storage: Store, name: string): number | null {
  const v = read(storage)[name];
  return typeof v === "number" && v >= 0 && v < 5000 ? v : null;
}

export function saveHeight(storage: Store, name: string, px: number): void {
  try {
    storage?.setItem(KEY, JSON.stringify({ ...read(storage), [name]: Math.round(px) }));
  } catch {
    // Storage blocked or full: the page works, it only moves while it loads.
  }
}

function browserStore(): Store {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

/** Keeps a box as tall as it was last time until its data is in (`ready`), so
 * a late answer fills its own box and pushes nothing under it (2026-12-29).
 * Phone and desktop are remembered apart. `held` is null once ready. */
export default function useHeldHeight<T extends HTMLElement>(
  name: string,
  ready: boolean,
): { ref: RefObject<T>; held: number | null; style: { minHeight: number } | undefined } {
  const key = `${name}.${usePhone() ? "phone" : "wide"}`;
  const ref = useRef<T>(null);
  const held = useMemo(() => (ready ? null : readHeight(browserStore(), key)), [key, ready]);
  useEffect(() => {
    if (ready) saveHeight(browserStore(), key, ref.current?.offsetHeight ?? 0);
  }, [key, ready]);
  return { ref, held, style: held ? { minHeight: held } : undefined };
}

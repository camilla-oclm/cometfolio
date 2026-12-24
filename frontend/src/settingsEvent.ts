import type { Settings } from "./api/client";

/** Tells the app shell that a page saved settings it shows or acts on too (the
 * base currency, whether to open on the welcome page), without a reload. */
const NAME = "settings-saved";

export function announceSettings(s: Settings): void {
  window.dispatchEvent(new CustomEvent<Settings>(NAME, { detail: s }));
}

export function onSettingsSaved(listen: (s: Settings) => void): () => void {
  const handler = (e: Event) => listen((e as CustomEvent<Settings>).detail);
  window.addEventListener(NAME, handler);
  return () => window.removeEventListener(NAME, handler);
}

// The colour theme: system (follow the device), light or dark.
//
// The choice is kept per browser in localStorage. Every read and write is in
// try/catch: a blocked storage must not break the page, it falls back to
// "system". The resolved theme ("light" or "dark") is written on <html> as
// data-theme, together with color-scheme (so date pickers, selects and
// scrollbars match) and the <meta name="theme-color"> of the browser bar.
// public/theme-init.js runs the same logic before React
// renders, so there is no flash of the wrong theme; keep the two in step.
//
// Charts draw to canvas and cannot read CSS variables, so they subscribe to
// the version below and re-read the tokens (chartTheme.ts) on every change.

export type ThemeChoice = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

export const THEME_KEY = "portfolio-theme";
/** Browser-bar colour per theme (the dark one is the app's original). */
export const THEME_META: Record<ResolvedTheme, string> = { dark: "#131313", light: "#ffffff" };

export function isChoice(v: unknown): v is ThemeChoice {
  return v === "system" || v === "light" || v === "dark";
}

export function readChoice(): ThemeChoice {
  try {
    const v = globalThis.localStorage?.getItem(THEME_KEY);
    return isChoice(v) ? v : "system";
  } catch {
    return "system";
  }
}

export function systemTheme(): ResolvedTheme {
  try {
    return globalThis.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function resolve(choice: ThemeChoice): ResolvedTheme {
  return choice === "system" ? systemTheme() : choice;
}

let version = 0;
const listeners = new Set<() => void>();

/** Writes the resolved theme on <html> and the browser-bar colour. */
export function applyTheme(choice: ThemeChoice = readChoice()): ResolvedTheme {
  const theme = resolve(choice);
  const doc = globalThis.document;
  if (doc) {
    const root = doc.documentElement;
    root.setAttribute("data-theme", theme);
    root.style.colorScheme = theme;
    doc.querySelector('meta[name="theme-color"]')?.setAttribute("content", THEME_META[theme]);
  }
  return theme;
}

function notify(): void {
  version += 1;
  listeners.forEach((l) => l());
}

export function setChoice(choice: ThemeChoice): void {
  try {
    globalThis.localStorage?.setItem(THEME_KEY, choice);
  } catch {
    /* blocked storage: the choice lasts until the page closes */
  }
  memory = choice;
  applyTheme(choice);
  notify();
}

/** Used when storage is blocked, so the switch still works in this tab. */
let memory: ThemeChoice | null = null;
export function currentChoice(): ThemeChoice {
  const stored = readChoice();
  return stored !== "system" || memory === null ? stored : memory;
}

/** The change signal: a counter that goes up on every theme change. */
export function themeVersion(): number {
  return version;
}

export function subscribeTheme(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

let installed = false;
/** Follows the system setting live (when the choice is "system") and other
 * tabs' changes. Call once at start-up. */
export function installTheme(): void {
  applyTheme(currentChoice());
  if (installed) return;
  installed = true;
  try {
    const mq = globalThis.matchMedia?.("(prefers-color-scheme: light)");
    mq?.addEventListener?.("change", () => {
      if (currentChoice() === "system") {
        applyTheme("system");
        notify();
      }
    });
  } catch {
    /* no matchMedia: the theme stays as set */
  }
  globalThis.addEventListener?.("storage", (e: StorageEvent) => {
    if (e.key === THEME_KEY || e.key === null) {
      memory = null;
      applyTheme(currentChoice());
      notify();
    }
  });
}

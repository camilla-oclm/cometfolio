// F5: when does a "/" key press open the global search?

export interface KeyLike {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  defaultPrevented?: boolean;
  target?: { tagName?: string; isContentEditable?: boolean } | null;
}

const TYPING_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT"]);

/** True when the user is in a place where "/" is a character, not a shortcut. */
export function isTypingTarget(target: KeyLike["target"]): boolean {
  if (!target) return false;
  return TYPING_TAGS.has((target.tagName ?? "").toUpperCase()) || target.isContentEditable === true;
}

/** "/" focuses the search, unless the user is typing in a field or holds a
 * modifier key (Ctrl, Cmd, Alt). Shift is allowed: on some layouts "/" needs it. */
export function shouldOpenSearch(e: KeyLike): boolean {
  if (e.key !== "/" || e.defaultPrevented) return false;
  if (e.ctrlKey || e.metaKey || e.altKey) return false;
  return !isTypingTarget(e.target);
}

/** The Research address for a ticker (the form the links elsewhere use). */
export function newsPath(ticker: string): string {
  return `/news?ticker=${encodeURIComponent(ticker.trim().toUpperCase())}`;
}

export function researchPath(ticker: string): string {
  return `/research?ticker=${encodeURIComponent(ticker.trim().toUpperCase())}`;
}

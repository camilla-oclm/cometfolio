// F4: which columns a table shows, remembered per browser. Pure load / save /
// merge logic (storage is passed in), so it is tested without a browser and
// the page still works when storage is blocked.

export interface ColumnDef {
  key: string;
  label: string;
  /** Cannot be hidden (the ticker). */
  locked?: boolean;
  /** Shown until the user says otherwise; default true. */
  defaultOn?: boolean;
}

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

/** What is saved: every key the table had when the choice was made, split by
 * the user's choice. A column added later is in neither list, so it takes
 * its default. */
interface Saved {
  on: string[];
  off: string[];
}

export function defaultVisible(cols: ColumnDef[]): Set<string> {
  return new Set(cols.filter((c) => c.locked || c.defaultOn !== false).map((c) => c.key));
}

function strings(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
}

/** The visible set from a saved value: unknown or retired keys are ignored,
 * new columns take their default, the locked ones are always in. */
export function mergeChoice(cols: ColumnDef[], saved: unknown): Set<string> {
  const base = defaultVisible(cols);
  if (!saved || typeof saved !== "object") return base;
  const on = new Set(strings((saved as Partial<Saved>).on));
  const off = new Set(strings((saved as Partial<Saved>).off));
  const out = new Set<string>();
  for (const c of cols) {
    if (c.locked) out.add(c.key);
    else if (on.has(c.key)) out.add(c.key);
    else if (off.has(c.key)) continue;
    else if (base.has(c.key)) out.add(c.key);
  }
  return out;
}

/** The set after a click on a column's checkbox (a locked column stays). */
export function toggleColumn(cols: ColumnDef[], visible: Set<string>, key: string): Set<string> {
  const col = cols.find((c) => c.key === key);
  if (!col || col.locked) return visible;
  const next = new Set(visible);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  return next;
}

export function serializeChoice(cols: ColumnDef[], visible: Set<string>): string {
  const saved: Saved = {
    on: cols.filter((c) => visible.has(c.key)).map((c) => c.key),
    off: cols.filter((c) => !visible.has(c.key)).map((c) => c.key),
  };
  return JSON.stringify(saved);
}

export function loadChoice(
  cols: ColumnDef[],
  storageKey: string,
  storage: StorageLike | null,
): Set<string> {
  try {
    const raw = storage?.getItem(storageKey);
    return mergeChoice(cols, raw ? JSON.parse(raw) : null);
  } catch {
    return defaultVisible(cols); // blocked storage or a damaged value
  }
}

/** False when the choice could not be kept (storage blocked or full). */
export function saveChoice(
  cols: ColumnDef[],
  storageKey: string,
  storage: StorageLike | null,
  visible: Set<string>,
): boolean {
  try {
    if (!storage) return false;
    storage.setItem(storageKey, serializeChoice(cols, visible));
    return true;
  } catch {
    return false;
  }
}

export function resetChoice(storageKey: string, storage: StorageLike | null): void {
  try {
    storage?.removeItem(storageKey);
  } catch {
    /* blocked storage: nothing to forget */
  }
}

/** The browser's localStorage, or null where reaching it throws. */
export function browserStorage(): StorageLike | null {
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null;
  }
}

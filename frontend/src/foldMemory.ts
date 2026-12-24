/** Which folding panels this browser left open or closed (PhoneFold's `keep`). */
type Store = Pick<Storage, "getItem" | "setItem"> | null;

const KEY = "portfolio.folds";

function read(storage: Store): Record<string, boolean> {
  try {
    const got = JSON.parse(storage?.getItem(KEY) ?? "{}");
    return got !== null && typeof got === "object" && !Array.isArray(got) ? got : {};
  } catch {
    return {}; // storage blocked, or something else wrote there
  }
}

/** True or false as the reader left it, null when they never touched it. */
export function readFold(storage: Store, name: string): boolean | null {
  const v = read(storage)[name];
  return typeof v === "boolean" ? v : null;
}

export function saveFold(storage: Store, name: string, open: boolean): void {
  try {
    storage?.setItem(KEY, JSON.stringify({ ...read(storage), [name]: open }));
  } catch {
    // Storage blocked or full: it folds, it is only not remembered.
  }
}

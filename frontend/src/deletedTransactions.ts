import type { Transaction } from "./api/client";

/** The transactions deleted in this browser, newest first, so one can be put
 * back after its Undo has gone (2026-12-24). They leave the server at once;
 * this list stays in the browser that deleted them. */
type Store = Pick<Storage, "getItem" | "setItem"> | null;

const KEY = "portfolio.deletedTransactions";
export const DELETED_KEPT = 20;

/** An id can be given out again after a delete, the time of entry cannot. */
const same = (a: Transaction, b: Transaction) => a.id === b.id && a.created_at === b.created_at;

function save(storage: Store, rows: Transaction[]): void {
  try {
    storage?.setItem(KEY, JSON.stringify(rows.slice(0, DELETED_KEPT)));
  } catch {
    // Storage blocked or full: the delete works, it is only not remembered.
  }
}

export function deletedTransactions(storage: Store): Transaction[] {
  try {
    const got = JSON.parse(storage?.getItem(KEY) ?? "[]");
    return Array.isArray(got) ? got : [];
  } catch {
    return [];
  }
}

export function rememberDeleted(storage: Store, t: Transaction): void {
  save(storage, [t, ...deletedTransactions(storage).filter((x) => !same(x, t))]);
}

export function forgetDeleted(storage: Store, t: Transaction): void {
  save(storage, deletedTransactions(storage).filter((x) => !same(x, t)));
}

/** The ones really gone: an undone or still waiting delete is in the log. */
export function restorable(deleted: Transaction[], log: Transaction[]): Transaction[] {
  return deleted.filter((d) => !log.some((t) => same(t, d)));
}

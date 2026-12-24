// F6: undo instead of "are you sure?". A delete is hidden at once and shown in
// a toast ("Deleted AAA alert · Undo") for 6 seconds; the request goes out when
// the 6 seconds run out or the page is left. This module is the store of
// pending deletes: no React, so it is tested with fake timers.

export const UNDO_MS = 6000;
/** A sent delete stays hidden this long so a reload that is still on its way
 * (with the old list) cannot bring the row back for a moment. */
export const SETTLE_MS = 3000;
export const FAILURE_NOTICE_MS = 8000;

export type DeleteKind = "transaction" | "cashflow" | "alert" | "watchlist" | "note" | "order" | "theme" | "asset" | "assetvalue";

export interface DeleteRequest {
  kind: DeleteKind;
  id: number;
  /** Other row ids hidden with this one (the second side of an exchange). */
  alsoHide?: number[];
  /** What the toast says was deleted: "AAA alert", "BUY of AAA". */
  label: string;
  /** An extra line the old question carried (a theme's tickers are left without one). */
  detail?: string;
  /** Sends the DELETE. `keepalive` is true when the page is going away. */
  send: (keepalive: boolean) => Promise<void>;
  /** The delete went through: refetch what depends on it. */
  onSent?: () => void;
  /** The delete failed: the row is back, show the message. */
  onError?: (message: string) => void;
}

export interface PendingView {
  key: string;
  kind: DeleteKind;
  id: number;
  label: string;
  detail?: string;
}

export interface Notice {
  key: string;
  message: string;
}

export interface DeleteView {
  pending: PendingView[];
  notices: Notice[];
}

/** Why the pending deletes were sent. "route": the app moved to another page. */
export type FlushReason = "route" | "leaving";

interface Entry extends DeleteRequest {
  key: string;
  state: "pending" | "sending" | "settling";
  timer: ReturnType<typeof setTimeout> | null;
}

export function deleteKey(kind: DeleteKind, id: number): string {
  return `${kind}:${id}`;
}

export function createDeleteStore(opts: { ms?: number; settleMs?: number } = {}) {
  const ms = opts.ms ?? UNDO_MS;
  const settleMs = opts.settleMs ?? SETTLE_MS;
  const entries = new Map<string, Entry>();
  let notices: Notice[] = [];
  let noticeSeq = 0;
  let view: DeleteView = { pending: [], notices: [] };
  let version = 0;
  const listeners = new Set<() => void>();
  const settledListeners = new Set<(reason: FlushReason | "timer") => void>();

  function publish() {
    version += 1;
    view = {
      pending: [...entries.values()]
        .filter((e) => e.state === "pending")
        .map(({ key, kind, id, label, detail }) => ({ key, kind, id, label, detail })),
      notices,
    };
    listeners.forEach((l) => l());
  }

  function release(e: Entry) {
    if (entries.get(e.key) === e) entries.delete(e.key);
    publish();
  }

  function addNotice(message: string) {
    const n = { key: `n${++noticeSeq}`, message };
    notices = [...notices, n];
    setTimeout(() => {
      notices = notices.filter((x) => x !== n);
      publish();
    }, FAILURE_NOTICE_MS);
  }

  /** Send once: only an entry still "pending" can be sent, so the timer, a
   * flush and an undo can never race into a second request or a send after
   * an undo. */
  function send(e: Entry, keepalive: boolean, reason: FlushReason | "timer") {
    if (e.state !== "pending") return;
    e.state = "sending";
    if (e.timer) clearTimeout(e.timer);
    e.timer = null;
    publish(); // leaves the toast; the row stays hidden
    let request: Promise<void>;
    try {
      request = e.send(keepalive);
    } catch (err) {
      request = Promise.reject(err);
    }
    request.then(
      () => {
        e.state = "settling";
        try {
          e.onSent?.();
        } catch {
          /* a page callback must not break the store */
        }
        settledListeners.forEach((l) => l(reason));
        setTimeout(() => release(e), settleMs);
      },
      (err: unknown) => {
        const message = err instanceof Error ? err.message : String(err);
        release(e); // the row comes back
        addNotice(`Could not delete ${e.label}: ${message}`);
        publish();
        try {
          e.onError?.(message);
        } catch {
          /* ignore */
        }
      },
    );
  }

  return {
    /** Hide the row and start its 6 seconds. */
    schedule(req: DeleteRequest) {
      const key = deleteKey(req.kind, req.id);
      if (entries.has(key)) return; // already deleted or being deleted
      const e: Entry = { ...req, key, state: "pending", timer: null };
      e.timer = setTimeout(() => send(e, false, "timer"), ms);
      entries.set(key, e);
      publish();
    },
    /** Put the row back; nothing is sent. Does nothing once the request is out. */
    undo(key: string) {
      const e = entries.get(key);
      if (!e || e.state !== "pending") return;
      if (e.timer) clearTimeout(e.timer);
      entries.delete(key);
      publish();
    },
    /** Send every pending delete now (the page is being left). Timers of the
     * flushed entries are cleared, so none fires a second request. */
    flush(reason: FlushReason) {
      const keepalive = reason === "leaving";
      for (const e of [...entries.values()]) send(e, keepalive, reason);
    },
    /** Ids hidden for a kind: pending, being sent, or just sent. */
    hiddenIds(kind: DeleteKind): Set<number> {
      const out = new Set<number>();
      for (const e of entries.values()) {
        if (e.kind !== kind) continue;
        out.add(e.id);
        for (const x of e.alsoHide ?? []) out.add(x);
      }
      return out;
    },
    isHidden(kind: DeleteKind, id: number): boolean {
      return entries.has(deleteKey(kind, id));
    },
    getView: () => view,
    getVersion: () => version,
    subscribe(l: () => void) {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    /** Called when a delete has gone through, with why it was sent. */
    onSettled(l: (reason: FlushReason | "timer") => void) {
      settledListeners.add(l);
      return () => settledListeners.delete(l);
    },
    dismissNotice(key: string) {
      notices = notices.filter((n) => n.key !== key);
      publish();
    },
  };
}

export type DeleteStore = ReturnType<typeof createDeleteStore>;

/** The one store the app shares. */
export const deletes: DeleteStore = createDeleteStore();

/** Rows without the ones whose delete is pending: pages filter on this at
 * render time, so a refetch while a delete waits cannot bring a row back. */
export function withoutHidden<T extends { id: number }>(rows: T[], hidden: Set<number>): T[] {
  return hidden.size === 0 ? rows : rows.filter((r) => !hidden.has(r.id));
}

/** The toast line: "Deleted AAA alert · Undo" (Undo is the button). */
export function toastText(p: PendingView): string {
  return `Deleted ${p.label}`;
}

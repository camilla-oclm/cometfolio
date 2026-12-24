import { useMemo, useSyncExternalStore } from "react";
import { sendDelete } from "../api/client";
import { DeleteKind, DeleteRequest, DeleteView, deletes, withoutHidden } from "../pendingDeletes";

/** The ids of a kind whose delete is waiting, in flight or just sent: hide them. */
export function useHiddenIds(kind: DeleteKind): Set<number> {
  const version = useSyncExternalStore(deletes.subscribe, deletes.getVersion);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  return useMemo(() => deletes.hiddenIds(kind), [kind, version]);
}

/** `rows` without the ones whose delete is pending. */
export function useVisible<T extends { id: number }>(kind: DeleteKind, rows: T[]): T[] {
  const hidden = useHiddenIds(kind);
  return useMemo(() => withoutHidden(rows, hidden), [rows, hidden]);
}

export function useDeleteView(): DeleteView {
  return useSyncExternalStore(deletes.subscribe, deletes.getView);
}

/** Hide the row now and send `DELETE path` after 10 seconds (or when the page
 * is left). Undo in the toast cancels it. */
export function deleteWithUndo(
  req: Omit<DeleteRequest, "send"> & { path: string },
): void {
  const { path, ...rest } = req;
  deletes.schedule({ ...rest, send: (keepalive) => sendDelete(path, keepalive) });
}

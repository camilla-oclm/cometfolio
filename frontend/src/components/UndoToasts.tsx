import { useEffect, useState, useSyncExternalStore } from "react";
import Icon from "./Icons";
import { useLocation } from "react-router";
import { useDeleteView } from "../hooks/useDeletes";
import { deletes, toastText } from "../pendingDeletes";
import { savedNotes } from "../savedNotes";

/** The "Deleted · Undo" toasts (F6) and the "Added: …" lines, rendered once in the app shell. It also
 * sends every pending delete when the page is left: a change of route (read
 * from the router, not from a component's unmount, which React StrictMode
 * fires twice in development), `pagehide`, and the tab turning hidden (the last
 * event a phone reliably fires; those two use keepalive requests). Returns
 * a counter that changes when a delete sent at a route change has landed, so
 * the shell can reload the page it moved to. */
export function useDeleteLifecycle(): number {
  const location = useLocation();
  const [epoch, setEpoch] = useState(0);

  useEffect(() => {
    deletes.flush("route");
  }, [location.pathname]);

  useEffect(() => {
    const leaving = () => deletes.flush("leaving");
    const onVisibility = () => {
      if (document.visibilityState === "hidden") leaving();
    };
    window.addEventListener("pagehide", leaving);
    document.addEventListener("visibilitychange", onVisibility);
    // The page moved on before the delete landed: its lists were fetched with
    // the row still there, so reload the page the user is now on.
    const off = deletes.onSettled((reason) => {
      if (reason === "route") setEpoch((n) => n + 1);
    });
    return () => {
      window.removeEventListener("pagehide", leaving);
      document.removeEventListener("visibilitychange", onVisibility);
      off();
    };
  }, []);

  return epoch;
}

export default function UndoToasts() {
  const { pending, notices } = useDeleteView();
  const saved = useSyncExternalStore(savedNotes.subscribe, savedNotes.get);
  if (pending.length === 0 && notices.length === 0 && saved.length === 0) return null;
  return (
    <div className="undo-toasts">
      <div role="status" aria-live="polite">
        {saved.map((n) => (
          <div key={n.key} className="undo-toast saved">
            <span className="undo-text">{n.message}</span>
          </div>
        ))}
        {pending.map((p) => (
          <div key={p.key} className="undo-toast">
            <span className="undo-text">
              {toastText(p)}
              {p.detail && <span className="undo-detail"> {p.detail}</span>}
            </span>
            <button type="button" className="undo-btn" onClick={() => deletes.undo(p.key)}>
              Undo
            </button>
          </div>
        ))}
      </div>
      <div role="alert">
        {notices.map((n) => (
          <div key={n.key} className="undo-toast failed">
            <span className="undo-text">{n.message}</span>
            <button
              type="button"
              className="undo-btn"
              aria-label="Dismiss"
              onClick={() => deletes.dismissNotice(n.key)}
            >
              <Icon name="close" inline />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

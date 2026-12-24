import { useCallback, useEffect, useReducer, useRef, useState } from "react";

/** Data older than this is reloaded when the page comes back to the front. */
export const STALE_MS = 5 * 60 * 1000;

export interface FetchState<T> {
  data: T | null;
  /** True for a first load, a change of inputs or a reload() call. NOT for a
   * background refresh: pages swap in a spinner on `loading`, and a refresh
   * must never do that (a half-typed form would be lost). */
  loading: boolean;
  /** A background refresh is under way; the old data is still on screen. */
  refreshing: boolean;
  error: string | null;
  /** When the data on screen was fetched (ms since the epoch). */
  updatedAt: number | null;
  /** The inputs (`deps`) this state belongs to. */
  key?: string;
}

interface FetchResult<T> extends FetchState<T> {
  reload: () => void;
}

type Action<T> =
  | { type: "start"; silent: boolean; clear: boolean; key?: string }
  | { type: "ok"; data: T; at: number }
  | { type: "fail"; silent: boolean; message: string };

export function fetchReducer<T>(s: FetchState<T>, a: Action<T>): FetchState<T> {
  switch (a.type) {
    case "start":
      // A deps change means we're now fetching a different thing (another
      // ticker): drop the old result so it is not shown during the fetch. A
      // reload() keeps the data. A silent start keeps everything as it is.
      if (a.silent) return { ...s, refreshing: true };
      return { ...s, key: a.key ?? s.key, data: a.clear ? null : s.data, loading: true, error: null };
    case "ok":
      return {
        key: s.key,
        data:
          // Same content: keep the same object, so nothing that depends on
          // it re-runs or resets (a form synced from the data, an open row).
          s.data !== null && JSON.stringify(s.data) === JSON.stringify(a.data) ? s.data : a.data,
        loading: false,
        refreshing: false,
        error: null,
        updatedAt: a.at,
      };
    case "fail":
      // A failed background refresh is not worth an error banner over data
      // that is still good; it keeps its old time and tries again next return.
      if (a.silent) return { ...s, refreshing: false };
      return { ...s, loading: false, refreshing: false, error: a.message };
  }
}

/** What a render with inputs `key` may show. The effect that starts the new
 * fetch runs after the first render with new inputs: until then the state is
 * still the old entity's (another ticker's chart under this name). */
export function stateFor<T>(s: FetchState<T>, key: string): FetchState<T> {
  if (s.key === undefined || s.key === key) return s;
  return { data: null, loading: true, refreshing: false, error: null, updatedAt: null, key };
}

export function isStale(updatedAt: number | null, now: number): boolean {
  return updatedAt !== null && now - updatedAt > STALE_MS;
}

interface VisibilityTarget {
  visibilityState: string;
  addEventListener: (type: "visibilitychange", fn: () => void) => void;
  removeEventListener: (type: "visibilitychange", fn: () => void) => void;
}

/** Calls `reload` once each time the page becomes visible while the data is
 * stale and no load is under way. Returns the clean-up. */
export function watchVisibility(
  doc: VisibilityTarget,
  read: () => { updatedAt: number | null; busy: boolean },
  reload: () => void,
): () => void {
  const onChange = () => {
    if (doc.visibilityState !== "visible") return;
    const { updatedAt, busy } = read();
    if (!busy && isStale(updatedAt, Date.now())) reload();
  };
  doc.addEventListener("visibilitychange", onChange);
  return () => doc.removeEventListener("visibilitychange", onChange);
}

/** Run an async loader, tracking loading/error state. Re-runs when `deps`
 * change. Reloads quietly (data stays on screen) when the page comes back to
 * the front and its data is older than five minutes. */
export function useFetch<T>(loader: () => Promise<T>, deps: unknown[] = []): FetchResult<T> {
  const [state, dispatch] = useReducer(fetchReducer<T>, {
    data: null,
    loading: true,
    refreshing: false,
    error: null,
    updatedAt: null,
    key: JSON.stringify(deps),
  });
  const [tick, setTick] = useState(0);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;
  const silentRef = useRef(false);
  const depsKey = JSON.stringify(deps);
  const prevDepsKey = useRef(depsKey);
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    let cancelled = false;
    const silent = silentRef.current;
    silentRef.current = false;
    const clear = prevDepsKey.current !== depsKey;
    prevDepsKey.current = depsKey;
    dispatch({ type: "start", silent: silent && !clear, clear, key: depsKey });
    loaderRef
      .current()
      .then((d) => {
        if (!cancelled) dispatch({ type: "ok", data: d, at: Date.now() });
      })
      .catch((e: Error) => {
        if (!cancelled) dispatch({ type: "fail", silent: silent && !clear, message: e.message });
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    if (typeof document === "undefined") return;
    return watchVisibility(
      document,
      () => ({
        updatedAt: stateRef.current.updatedAt,
        busy: stateRef.current.loading || stateRef.current.refreshing,
      }),
      () => {
        silentRef.current = true;
        setTick((t) => t + 1);
      },
    );
  }, []);

  const view = stateFor(state, depsKey);
  return {
    data: view.data,
    loading: view.loading,
    refreshing: view.refreshing,
    error: view.error,
    updatedAt: view.updatedAt,
    reload,
  };
}

/** Calls `reload` when `signal` changes (not on mount): a "something was
 * written, read again" counter. Passed as a `useFetch` dependency it would
 * drop the data and swap the panel for a spinner. */
export function useReloadOn(signal: unknown, reload: () => void): void {
  const key = JSON.stringify(signal);
  const prev = useRef(key);
  useEffect(() => {
    if (prev.current === key) return;
    prev.current = key;
    reload();
  }, [key, reload]);
}

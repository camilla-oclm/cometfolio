import { useMemo, useState } from "react";

export type SortDir = "asc" | "desc";
type SortValue = string | number | null | undefined;
type Accessor<T> = (row: T) => SortValue;

export interface Sort<T> {
  rows: T[];
  key: string | null;
  dir: SortDir;
  toggle: (key: string, numericDefault?: boolean) => void;
}

/** Client-side column sorting for tables. With no active key the rows keep
 * their server order; clicking a header sorts (numeric columns start
 * descending, text ascending), clicking it again flips the direction.
 * Nulls always sort last. Keys map to row fields unless an accessor is
 * given for derived columns. */
export function useSort<T>(
  rows: T[] | null | undefined,
  accessors: Record<string, Accessor<T>> = {}
): Sort<T> {
  const [state, setState] = useState<{ key: string; dir: SortDir } | null>(null);

  function toggle(key: string, numericDefault = false) {
    setState((s) =>
      s && s.key === key
        ? { key, dir: s.dir === "asc" ? "desc" : "asc" }
        : { key, dir: numericDefault ? "desc" : "asc" }
    );
  }

  const sorted = useMemo(() => {
    const list = rows ?? [];
    if (!state) return list;
    const get =
      accessors[state.key] ??
      ((r: T) => (r as Record<string, SortValue>)[state.key]);
    const sign = state.dir === "asc" ? 1 : -1;
    return [...list].sort((a, b) => {
      const va = get(a);
      const vb = get(b);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      if (typeof va === "number" && typeof vb === "number") return (va - vb) * sign;
      return (
        String(va).localeCompare(String(vb), undefined, { sensitivity: "base" }) * sign
      );
    });
    // accessors are inline literals at call sites; state/rows drive re-sorts
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, state]);

  return { rows: sorted, key: state?.key ?? null, dir: state?.dir ?? "asc", toggle };
}

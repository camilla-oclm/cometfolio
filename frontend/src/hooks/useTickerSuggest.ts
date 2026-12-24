import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import {
  SEARCH_DEBOUNCE_MS,
  Suggestion,
  SymbolMatch,
  createLatest,
  mergeSuggestions,
  shouldSearch,
} from "../tickerSuggest";
import { useFetch } from "./useFetch";

/** The suggestion list for what is typed in a ticker field: the user's own
 * holdings and watchlist first, then Yahoo's matches (asked 250 ms after the
 * last key press; a slower, older answer never replaces a newer one). When
 * Yahoo fails the known tickers are still offered. */
export function useTickerSuggest(query: string, active = true): Suggestion[] {
  const known = useFetch(() => api.knownTickers(), []);
  const [matches, setMatches] = useState<SymbolMatch[]>([]);
  const latest = useRef(createLatest());

  useEffect(() => {
    const seq = latest.current;
    if (!active || !shouldSearch(query)) {
      seq.cancel();
      setMatches([]);
      return;
    }
    const timer = window.setTimeout(() => {
      const ticket = seq.next();
      api
        .search(query.trim())
        .then((rows) => seq.isCurrent(ticket) && setMatches(Array.isArray(rows) ? rows : []))
        .catch(() => seq.isCurrent(ticket) && setMatches([]));
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [query, active]);

  useEffect(() => () => latest.current.cancel(), []);

  return useMemo(
    () =>
      mergeSuggestions(
        query,
        known.data ?? { holdings: [], watchlist: [] },
        shouldSearch(query) ? matches : [],
      ),
    [query, known.data, matches],
  );
}

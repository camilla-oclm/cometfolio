// The ordering and merging behind every ticker suggestion list (E10): the
// ticker fields of Add transaction, Add to watchlist, New alert and Research,
// and the global search box (F5). Pure, so it is tested without a browser.

/** One row of GET /api/search. */
export interface SymbolMatch {
  symbol: string;
  name: string;
  exchange: string;
  type: string;
}

export interface KnownSets {
  holdings: string[];
  watchlist: string[];
}

export type KnownKind = "holding" | "watchlist";

export interface Suggestion extends SymbolMatch {
  /** Set when the symbol is already a holding or on the watchlist. */
  known: KnownKind | null;
}

export const MIN_QUERY = 2;
export const SEARCH_DEBOUNCE_MS = 250;
export const MAX_SUGGESTIONS = 10;

/** Whether a typed query is worth a Yahoo request (two characters or more). */
export function shouldSearch(query: string): boolean {
  return query.trim().length >= MIN_QUERY;
}

/** Known tickers first (holdings, then watchlist), then Yahoo's matches in
 * its own order. One row per symbol: a Yahoo match for a known symbol adds its
 * name, exchange and type to the known row. A known ticker is offered when
 * the query is empty or part of its symbol; a Yahoo match is always kept (it
 * may match on the company name, which is the point). */
export function mergeSuggestions(
  query: string,
  known: KnownSets,
  matches: SymbolMatch[],
  limit = MAX_SUGGESTIONS,
): Suggestion[] {
  const q = query.trim().toUpperCase();
  const kinds = new Map<string, KnownKind>();
  for (const t of known.watchlist) kinds.set(t.toUpperCase(), "watchlist");
  for (const t of known.holdings) kinds.set(t.toUpperCase(), "holding"); // holding wins

  const byYahoo = new Map<string, SymbolMatch>();
  for (const m of matches) {
    const sym = (m.symbol || "").trim().toUpperCase();
    if (sym && !byYahoo.has(sym)) byYahoo.set(sym, m);
  }

  const out: Suggestion[] = [];
  const seen = new Set<string>();
  const add = (sym: string, kind: KnownKind | null) => {
    if (seen.has(sym)) return;
    seen.add(sym);
    const y = byYahoo.get(sym);
    out.push({
      symbol: sym,
      name: y?.name ?? "",
      exchange: y?.exchange ?? "",
      type: y?.type ?? "",
      known: kind,
    });
  };

  const knownOrdered = [
    ...known.holdings.map((t) => t.toUpperCase()),
    ...known.watchlist.map((t) => t.toUpperCase()),
  ];
  for (const sym of knownOrdered) {
    const hit = q === "" || sym.includes(q) || byYahoo.has(sym);
    if (hit) add(sym, kinds.get(sym) ?? null);
  }
  for (const sym of byYahoo.keys()) add(sym, kinds.get(sym) ?? null);
  return out.slice(0, limit);
}

/** The answer to a search typed last is the only one allowed to land: each
 * request takes a ticket, and only the newest ticket is current. */
export function createLatest() {
  let latest = 0;
  return {
    next(): number {
      latest += 1;
      return latest;
    },
    isCurrent(ticket: number): boolean {
      return ticket === latest;
    },
    /** Make every pending answer stale (the field was cleared or unmounted). */
    cancel() {
      latest += 1;
    },
  };
}

/** The highlighted row after a key press in the list: -1 means none. Arrows
 * wrap round; with no list nothing is highlighted. */
export function moveActive(current: number, key: "ArrowDown" | "ArrowUp", count: number): number {
  if (count <= 0) return -1;
  if (key === "ArrowDown") return current < 0 || current >= count - 1 ? 0 : current + 1;
  return current <= 0 ? count - 1 : current - 1;
}

const TYPE_WORDS: Record<string, string> = {
  EQUITY: "Share",
  ETF: "ETF",
  MUTUALFUND: "Fund",
  INDEX: "Index",
  CRYPTOCURRENCY: "Crypto",
  CURRENCY: "Currency",
  FUTURE: "Future",
};

/** Yahoo's quote type in plain words; an unknown type shows as it comes, in
 * sentence case. The API keeps Yahoo's own value. */
export function typeWord(type: string): string {
  const t = (type || "").trim();
  if (!t) return "";
  const known = TYPE_WORDS[t.toUpperCase()];
  if (known) return known;
  return t.charAt(0).toUpperCase() + t.slice(1).toLowerCase();
}

/** Short text under a suggestion's symbol: "Acme Corp · XETRA · Share". */
export function suggestionDetail(s: Suggestion): string {
  return [s.name, s.exchange, typeWord(s.type)].filter(Boolean).join(" · ");
}

/** What a search field (the global search, Research) means by text that was
 * typed and submitted with nothing highlighted: an exact symbol (any case)
 * among the known tickers or Yahoo's matches wins; otherwise Yahoo's first
 * match (a company name); otherwise the text, upper-cased. */
export function resolveTyped(text: string, known: KnownSets, matches: SymbolMatch[]): string {
  const typed = text.trim();
  if (!typed) return "";
  const upper = typed.toUpperCase();
  const knownHit = [...known.holdings, ...known.watchlist].find((t) => t.toUpperCase() === upper);
  if (knownHit) return knownHit.toUpperCase();
  const exact = matches.find((m) => (m.symbol || "").trim().toUpperCase() === upper);
  if (exact) return exact.symbol.trim().toUpperCase();
  const first = matches.find((m) => (m.symbol || "").trim());
  return first ? first.symbol.trim().toUpperCase() : upper;
}

export interface ResolveDeps {
  known: () => Promise<KnownSets>;
  search: (q: string) => Promise<SymbolMatch[]>;
}

/** How long Enter waits for the search before it goes with the typed text
 * (a slow Yahoo must not leave the field looking dead). */
export const RESOLVE_WAIT_MS = 2500;

/** resolveTyped with its inputs fetched on the spot, so it works however
 * fast the user typed. A ticker of your own typed in full goes at once, with
 * no search. A failed or slow search, or a failed known-list, falls back to
 * what is left (finally the typed text). */
export async function resolveTicker(
  text: string,
  deps: ResolveDeps,
  waitMs = RESOLVE_WAIT_MS,
): Promise<string> {
  const typed = text.trim();
  if (!typed) return "";
  const known = await deps.known().catch(() => ({ holdings: [], watchlist: [] }) as KnownSets);
  const upper = typed.toUpperCase();
  const own = [...known.holdings, ...known.watchlist].some((t) => t.toUpperCase() === upper);
  if (own || !shouldSearch(typed)) return resolveTyped(typed, known, []);
  let timer: ReturnType<typeof setTimeout> | undefined;
  const tooSlow = new Promise<SymbolMatch[]>((resolve) => {
    timer = setTimeout(() => resolve([]), waitMs);
  });
  const matches = await Promise.race([
    deps.search(typed).catch(() => [] as SymbolMatch[]),
    tooSlow,
  ]);
  clearTimeout(timer);
  return resolveTyped(typed, known, Array.isArray(matches) ? matches : []);
}

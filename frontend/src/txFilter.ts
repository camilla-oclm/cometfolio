/** The Transactions list's filter and paging (2026-11-14 review F1), kept out
 * of the page so it can be tested without a DOM. The filter lives in the
 * address (`?tx_ticker=AAPL&tx_type=BUY&tx_year=2025`), so a reload or a
 * shared link keeps it. */

export const PAGE_SIZE = 50;

export const TX_TYPES = ["BUY", "SELL", "DIVIDEND", "RSU"] as const;

export interface TxFilter {
  ticker: string;
  type: string;
  year: string;
}

interface TxLike {
  ticker: string;
  type: string;
  date: string;
}

export function isFiltered(f: TxFilter): boolean {
  return f.ticker.trim() !== "" || f.type !== "" || f.year !== "";
}

export function parseTxFilter(params: URLSearchParams): TxFilter {
  const type = (params.get("tx_type") ?? "").toUpperCase();
  const year = params.get("tx_year") ?? "";
  return {
    ticker: params.get("tx_ticker") ?? "",
    type: (TX_TYPES as readonly string[]).includes(type) ? type : "",
    year: /^\d{4}$/.test(year) ? year : "",
  };
}

/** A copy of `params` with the filter written in; empty parts are left out
 * and other parameters are untouched. */
export function writeTxFilter(params: URLSearchParams, f: TxFilter): URLSearchParams {
  const next = new URLSearchParams(params);
  const set = (key: string, value: string) => {
    if (value) next.set(key, value);
    else next.delete(key);
  };
  set("tx_ticker", f.ticker.trim());
  set("tx_type", f.type);
  set("tx_year", f.year);
  return next;
}

export function filterTransactions<T extends TxLike>(rows: T[], f: TxFilter): T[] {
  const ticker = f.ticker.trim().toUpperCase();
  return rows.filter(
    (r) =>
      (ticker === "" || r.ticker.toUpperCase().startsWith(ticker)) &&
      (f.type === "" || r.type === f.type) &&
      (f.year === "" || r.date.startsWith(f.year)),
  );
}

/** The years that occur in the list, newest first. */
export function txYears(rows: { date: string }[]): string[] {
  return [...new Set(rows.map((r) => r.date.slice(0, 4)))].sort().reverse();
}

/** The first `pages` pages of PAGE_SIZE rows. */
export function pageRows<T>(rows: T[], pages: number): T[] {
  return rows.slice(0, pages * PAGE_SIZE);
}

/** "Showing 50 of 90 matching (120 in all)": what is on screen, what matched,
 * what exists. */
export function countLine(shown: number, matching: number, total: number): string {
  const noun = (n: number) => (n === 1 ? "transaction" : "transactions");
  if (matching === total) {
    return shown < matching ? `Showing ${shown} of ${matching} ${noun(matching)}` : `${matching} ${noun(matching)}`;
  }
  if (matching === 0) return `No ${noun(1)} matches (${total} in all)`;
  return shown < matching
    ? `Showing ${shown} of ${matching} matching (${total} in all)`
    : `${matching} matching (${total} in all)`;
}

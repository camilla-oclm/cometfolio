/** Share one request between readers that ask at the same moment (2026-11-14
 * review C9: /api/portfolio/tickers was fetched 2-3 times per page, once by
 * the page and once by each ticker list on it). The answer is kept for a
 * short window, long enough for every reader that mounts together and short
 * enough that a ticker added a moment ago shows up. A failure is not kept. */
export function shareFetch<T>(loader: () => Promise<T>, windowMs = 2000): () => Promise<T> {
  let current: Promise<T> | null = null;
  let startedAt = 0;
  return () => {
    if (current && Date.now() - startedAt < windowMs) return current;
    startedAt = Date.now();
    const p = loader();
    current = p;
    p.catch(() => {
      if (current === p) current = null;
    });
    return p;
  };
}

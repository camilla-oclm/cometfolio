import { api } from "../api/client";
import { useFetch } from "../hooks/useFetch";

/** <datalist> of the user's holdings + watchlist tickers, so any ticker
 * input can offer "your" symbols first while still accepting free text. */
export default function TickerDatalist({ id }: { id: string }) {
  const known = useFetch(() => api.knownTickers(), []);
  const holdings = known.data?.holdings ?? [];
  const watchlist = (known.data?.watchlist ?? []).filter((t) => !holdings.includes(t));
  return (
    <datalist id={id}>
      {holdings.map((t) => (
        <option key={t} value={t}>
          Holding
        </option>
      ))}
      {watchlist.map((t) => (
        <option key={t} value={t}>
          Watchlist
        </option>
      ))}
    </datalist>
  );
}

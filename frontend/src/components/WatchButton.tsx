import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api/client";
import { useFetch } from "../hooks/useFetch";

/** Research's "Add to watchlist": one press, no form (the target, the zone and
 * the notes are set on the Watchlist page). A ticker already there shows a
 * link to the list instead. */
export default function WatchButton({ ticker }: { ticker: string }) {
  const known = useFetch(() => api.knownTickers(), []);
  const [added, setAdded] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<{ ticker: string; text: string } | null>(null);

  async function add() {
    setSaving(true);
    setError(null);
    try {
      await api.addWatchlist(ticker, null, "");
      setAdded((a) => [...a, ticker]);
    } catch (err) {
      setError({ ticker, text: (err as Error).message });
    } finally {
      setSaving(false);
    }
  }

  // Not before the list is read: the button would offer what is already there.
  if (!known.data && !known.error) return null;
  if (added.includes(ticker) || known.data?.watchlist.includes(ticker))
    return (
      <Link className="watch-on" to="/watchlist" title="Open the watchlist">
        ✓ On your watchlist
      </Link>
    );
  return (
    <>
      <button type="button" className="ghost" disabled={saving} onClick={add}>
        {saving ? "Adding…" : "＋ Add to watchlist"}
      </button>
      {error?.ticker === ticker && (
        <span role="alert" style={{ color: "var(--red)", fontSize: 12 }}>
          {error.text}
        </span>
      )}
    </>
  );
}

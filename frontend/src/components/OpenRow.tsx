import { Link } from "react-router";
import { researchPath } from "../globalSearch";

/** The arrow in a row's first cell. The row itself takes the press, so the
 * arrow has no handler of its own: a click or Enter on it reaches the row. */
export function RowArrow({ open, ticker }: { open: boolean; ticker: string }) {
  return (
    <button
      type="button"
      className="ghost row-expander"
      aria-expanded={open}
      aria-label={`${ticker}: ${open ? "hide" : "show"} details`}
    >
      {open ? "▾" : "▸"}
    </button>
  );
}

/** The top of an open row on Portfolio and Watchlist: the full name, and the
 * way to Research. A press on a row opens it; only what looks like a link or
 * a button leads to another page (2026-12-29). */
export function OpenRowHead({ ticker, name }: { ticker: string; name: string | null }) {
  return (
    <div className="open-row-head">
      <span className="open-row-name">{name || ticker}</span>
      <Link to={researchPath(ticker)} className="button">
        Open research
      </Link>
    </div>
  );
}

import { ConductCheck, ConductReport, api } from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { fmtDay } from "./CallRegistry";
import { ErrorNote, Fold, Hint, Spinner } from "./ui";
import PhoneFold from "./PhoneFold";

/* Conduct checks, live (2026-09-06 review U13, WP6): the journal's
 * quarterly audit as deterministic checks over the last 90 days of the
 * trade log — round trips, small adds, chasing, the disposition effect,
 * churn, fee drag — each ok / notice / warn with its evidence, plus what
 * the next trade on a name would trigger. Since 2026-09-09 (mobile review
 * F14) the card shows its verdict line and opens into the checks on tap. */

export const LEVEL_META: Record<string, { dot: string; label: string }> = {
  ok: { dot: "●", label: "ok" },
  notice: { dot: "●", label: "notice" },
  warn: { dot: "●", label: "warn" },
};

/** The one-line headline: "2 habits flagged: Round trips, Churn" / "clean". */
export function conductHeadline(report: Pick<ConductReport, "checks" | "window_days">): string {
  const flagged = report.checks.filter((c) => c.level !== "ok");
  if (flagged.length === 0) return `clean over the last ${report.window_days} days`;
  return `${flagged.length} habit${flagged.length === 1 ? "" : "s"} flagged: ${flagged.map((c) => c.label).join(", ")}`;
}

export function CheckRow({ check }: { check: ConductCheck }) {
  return (
    <div className={`conduct-check ${check.level}`}>
      <span className="dot" title={check.level}>
        {LEVEL_META[check.level]?.dot ?? "●"}
      </span>
      <div>
        <strong>{check.label}</strong>
        <span className="muted"> · {check.detail}</span>
      </div>
    </div>
  );
}

export default function ConductPanel() {
  const conduct = useFetch(() => api.conduct(), []);
  const data = conduct.data;
  const flags = data ? Object.entries(data.next_trade_flags) : [];
  const flagged = data ? data.checks.filter((c) => c.level !== "ok").length : 0;
  return (
    <PhoneFold
      className="conduct-panel"
      keep="portfolio.conduct"
      title="Conduct"
      note={
        data && (
          <span style={{ color: flagged ? "var(--amber)" : "var(--green)" }}>
            {flagged ? `${flagged} flagged` : "clean"}
          </span>
        )
      }
      aside={
        data && (
          <span className="muted" style={{ fontSize: 12 }}>
            last {data.window_days} days · {data.trades} trade{data.trades === 1 ? "" : "s"} since{" "}
            {fmtDay(data.since)}
          </span>
        )
      }
    >
      {conduct.error && <ErrorNote message={conduct.error} />}
      {!data ? (
        !conduct.error && <Spinner label="Checking the trade log…" />
      ) : (
        <>
          <Fold
            summary={
              <span style={{ color: flagged ? "var(--amber)" : "var(--green)", fontWeight: 600 }}>
                {conductHeadline(data)}
              </span>
            }
          >
            {data.checks.map((c) => (
              <CheckRow key={c.key} check={c} />
            ))}
            {flags.length > 0 && (
              <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                <strong>Next trade would…</strong>{" "}
                {flags.map(([t, bits]) => `${t}: ${bits.join(" / ")}`).join(" · ")}
              </div>
            )}
          </Fold>
          <Hint>
            The journal's audit, checked live: round trips (a buy within 30 days of selling the
            same name), small adds (buys under the soft minimum), chasing (a buy after a ≥10%
            rise over five sessions), the disposition effect (winners sold while losers are held
            below cost), churn (adds to one name; trades against the slot budget) and fee drag —
            each ok / notice / warn with its evidence.{" "}
            {data.min_trade_amount
              ? `Soft minimum per trade: ${data.min_trade_amount.toLocaleString()} ${data.currency} (Settings → Conduct).`
              : "Set a soft minimum per trade in Settings → Conduct to flag small adds."}{" "}
            The Moves desk reads these same checks and must size around a flagged habit; the
            Placed and Filled forms show a name's flag before you write.
          </Hint>
        </>
      )}
    </PhoneFold>
  );
}

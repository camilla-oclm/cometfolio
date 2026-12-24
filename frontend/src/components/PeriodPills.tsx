import { PERIODS } from "../chartWindow";

/** The chart period pills (1mo · 3mo · 6mo · 1y · All) — the Dashboard's two
 * charts and the Goal page's plan-vs-actual chart share them. */
export default function PeriodPills({
  value,
  onChange,
}: {
  value: number | null;
  onChange: (days: number | null) => void;
}) {
  return (
    <div className="period-pills" style={{ display: "inline-flex", gap: 4, flexWrap: "wrap" }}>
      {PERIODS.map((p) => (
        <button
          key={p.label}
          type="button"
          className={"ghost" + (value === p.days ? " active" : "")}
          style={{ padding: "3px 9px", fontSize: 12 }}
          onClick={() => onChange(p.days)}
        >
          {p.label}
        </button>
      ))}
    </div>
  );
}

import { useState } from "react";

import { CATEGORICAL, DOWN, GRID, INK, INK_MUTED, LINE, RISK_AREA, SURFACE_2, X_LABEL } from "../chartTheme";
import Chart from "../components/Chart";
import { api, RiskReport, ThemeExposure } from "../api/client";
import DepositCalculator from "../components/DepositCalculator";
import { ThemeDot } from "../components/Themes";
import { useFetch } from "../hooks/useFetch";
import { fmtNum, fmtPct, fmtPct1, themeColor } from "../format";
import { annualizedLine } from "../riskRules";
import { AsOf, EmptyState, ErrorNote, Spinner, StatCard } from "../components/ui";

const BAR_COLORS = CATEGORICAL;

export default function Risk() {
  const risk = useFetch(() => api.risk(), []);

  if (risk.loading) return <Spinner label="Computing risk statistics…" />;
  if (risk.error) return <ErrorNote message={risk.error} />;
  const r = risk.data!;
  const m = r.metrics;

  if (r.weights.length === 0 && m.sample_days === 0) {
    return (
      <>
        <h1 className="page-title">Risk</h1>
        <div className="panel">
          <EmptyState icon="🛡️" title="No data yet">
            Risk statistics appear once you have holdings and price history.
          </EmptyState>
        </div>
      </>
    );
  }

  return (
    <>
      <h1 className="page-title">Risk & Concentration</h1>
      <p className="page-sub">
        Based on {m.sample_days} trading days of your time-weighted returns
        {m.benchmark ? ` · benchmark ${m.benchmark}` : ""} · risk-free rate assumed{" "}
        {m.risk_free_rate_pct}%.
        <AsOf at={risk.updatedAt} />
      </p>

      <div className="grid stat-cards six">
        {/* The actual return leads; the annualized extrapolation is the
            sub-line — under a year it exaggerates hot streaks, and the page
            shouldn't lead with its least trustworthy number. */}
        <StatCard
          label={`Return (${m.sample_days} days)`}
          value={m.period_return_pct == null ? "—" : fmtPct(m.period_return_pct)}
          sub={annualizedLine(m.sample_days, m.period_return_pct, m.annualized_return_pct)}
        />
        <StatCard
          label="Volatility (ann.)"
          value={fmtPct1(m.annualized_volatility_pct)}
        />
        <StatCard label="Sharpe ratio" value={m.sharpe == null ? "—" : fmtNum(m.sharpe)} />
        <StatCard
          label="Max drawdown"
          value={fmtPct1(m.max_drawdown_pct)}
          subColor="var(--red)"
        />
        <StatCard
          label={`Beta vs ${m.benchmark}`}
          value={m.beta == null ? "—" : m.beta.toFixed(2)}
          sub={m.correlation == null ? undefined : `correlation ${m.correlation}`}
        />
        <StatCard
          className="one-line"
          label="Best / worst day"
          value={
            m.best_day_pct == null || m.worst_day_pct == null
              ? "—"
              : `${fmtPct1(m.best_day_pct)} / ${fmtPct1(m.worst_day_pct)}`
          }
        />
      </div>

      {r.flags.length > 0 && (
        <div className="panel mt">
          <h3>What stands out</h3>
          <div className="signal-list">
            {r.flags.map((f, i) => (
              <div className="signal-row" key={i}>
                <span className={`badge ${f.level === "warn" ? "bearish" : "neutral"}`}>
                  {f.level === "warn" ? "Heads-up" : "Note"}
                </span>
                <span>{f.text}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {r.drawdown.length > 0 && (
        <div className="panel mt">
          <h3>Drawdown from peak</h3>
          <Chart option={drawdownOption(r)} style={{ height: 240 }} notMerge />
        </div>
      )}

      <div className="grid cols-2 mt">
        <SectorPositionsPanel r={r} />

        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          {r.themes.length > 0 && <ThemesPanel r={r} />}
          <ExposurePanel title="Currency exposure" rows={r.currencies} />
        </div>
      </div>
    </>
  );
}

/** Sector exposure and position weights as ONE hierarchy: a bar per
 * sector, tap to unfold its positions on the same 0-100 scale. Positions
 * wear their sector's hue (identity), overridden by the concentration
 * warning colors a heavy single name earns. */
function SectorPositionsPanel({ r }: { r: RiskReport }) {
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const bySector = new Map<string, RiskReport["weights"]>();
  for (const w of r.weights) {
    const list = bySector.get(w.sector) ?? [];
    list.push(w); // weights are globally weight-desc; groups inherit it
    bySector.set(w.sector, list);
  }

  function toggle(label: string) {
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(label)) next.delete(label);
      else next.add(label);
      return next;
    });
  }

  return (
    <div className="panel">
      <h3>Sectors &amp; positions</h3>
      <div className="muted" style={{ fontSize: 12, marginBottom: 10 }}>
        {r.weights.length} positions behave like ~{r.effective_positions ?? "—"}{" "}
        equally weighted ones (concentration-adjusted). Tap a sector to unfold
        its positions.
      </div>
      {r.sectors.map((s, i) => {
        const members = bySector.get(s.label) ?? [];
        const isOpen = open.has(s.label);
        const color = BAR_COLORS[i % BAR_COLORS.length];
        return (
          <div key={s.label} style={{ marginBottom: 10 }}>
            <button
              type="button"
              onClick={() => toggle(s.label)}
              aria-expanded={isOpen}
              style={{
                display: "block",
                width: "100%",
                background: "transparent",
                border: "none",
                padding: "4px 0",
                cursor: "pointer",
                textAlign: "left",
                font: "inherit",
                color: "inherit",
              }}
            >
              <div className="row-split" style={{ marginBottom: 4 }}>
                <span style={{ fontWeight: 600 }}>
                  <span className="muted" style={{ fontSize: 11 }}>
                    {isOpen ? "▾" : "▸"}
                  </span>{" "}
                  {s.label}{" "}
                  <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
                    · {members.length} position{members.length === 1 ? "" : "s"}
                  </span>
                </span>
                <span className="muted">{fmtPct1(s.pct)}</span>
              </div>
              <div className="bar-track">
                <div
                  className="bar-fill"
                  style={{ width: `${Math.min(s.pct, 100)}%`, background: color }}
                />
              </div>
            </button>
            {isOpen && (
              <div style={{ marginLeft: 16, marginTop: 6 }}>
                {members.map((w) => (
                  <div key={w.ticker} style={{ marginBottom: 8 }}>
                    <div className="row-split" style={{ marginBottom: 3 }}>
                      <span style={{ fontSize: 13 }}>
                        <strong>{w.ticker}</strong>{" "}
                        <span className="muted" style={{ fontSize: 12 }}>
                          {w.name}
                        </span>
                      </span>
                      <span className="muted" style={{ fontSize: 13 }}>
                        {fmtPct1(w.weight_pct)}
                      </span>
                    </div>
                    <div className="bar-track" style={{ height: 6 }}>
                      <div
                        className="bar-fill"
                        style={{
                          width: `${Math.min(w.weight_pct, 100)}%`,
                          background:
                            w.weight_pct > 25
                              ? "var(--red)"
                              : w.weight_pct > 15
                                ? "var(--amber)"
                                : color,
                          opacity: 0.85,
                        }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** The investor's own cross-sector themes, each measured against its cap —
 * the concentration sector taxonomy can't see — then the holdings in no
 * theme. Themes are set on the Watchlist / Portfolio rows or in Settings. */
function ThemesPanel({ r }: { r: RiskReport }) {
  return (
    <div className="panel">
      <h3>Themes</h3>
      {r.themes.map((t) => (
        <ThemeBar key={t.id} theme={t} />
      ))}
      {r.unthemed.length > 0 && (
        <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
          No theme · {fmtPct1(r.unthemed_pct)}: {r.unthemed.join(", ")}
        </div>
      )}
      <DepositCalculator />
    </div>
  );
}

function ThemeBar({ theme: t }: { theme: ThemeExposure }) {
  const over = t.cap_pct != null && t.pct > t.cap_pct;
  return (
    <div style={{ marginTop: 10 }}>
      <div className="row-split" style={{ marginBottom: 4, gap: 8 }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
          <ThemeDot color={t.color} />
          <span className="theme-name" style={{ fontWeight: 600 }}>{t.name}</span>
        </span>
        <span style={{ whiteSpace: "nowrap" }}>
          <span style={{ fontWeight: 600, color: over ? "var(--red)" : undefined }}>
            {fmtPct1(t.pct)}
          </span>
          {t.cap_pct != null && (
            <span className="muted"> of {fmtPct1(t.cap_pct)} cap</span>
          )}
          {over && (
            <span className="badge bearish" style={{ marginLeft: 6 }}>
              above cap
            </span>
          )}
        </span>
      </div>
      <div className="bar-track" style={{ position: "relative" }}>
        <div
          className="bar-fill"
          style={{
            width: `${Math.min(t.pct, 100)}%`,
            background: over ? "var(--red)" : themeColor(t.color),
          }}
        />
        {t.cap_pct != null && (
          <div
            title={`cap ${fmtPct1(t.cap_pct)}`}
            style={{
              position: "absolute",
              left: `${Math.min(t.cap_pct, 100)}%`,
              top: -2,
              bottom: -2,
              width: 2,
              background: "var(--text)",
              opacity: 0.7,
            }}
          />
        )}
      </div>
      <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
        {t.tickers.length ? `Held: ${t.tickers.join(", ")}` : "No member is currently held."}
      </div>
      {t.unpriced.length > 0 && (
        <div style={{ fontSize: 12, marginTop: 4, color: "var(--amber)" }}>
          ⚠ Held but no live price: {t.unpriced.join(", ")} — real exposure
          the {fmtPct1(t.pct)} can't count right now.
        </div>
      )}
      {t.unmatched.length > 0 && (
        <div style={{ fontSize: 12, marginTop: 4, color: "var(--amber)" }}>
          ⚠ Matches nothing held or watchlisted: {t.unmatched.join(", ")} —
          typo or delisted? It counts as zero. Fix it in Settings → Themes.
        </div>
      )}
    </div>
  );
}

function ExposurePanel({ title, rows }: { title: string; rows: { label: string; pct: number }[] }) {
  return (
    <div className="panel">
      <h3>{title}</h3>
      {rows.length === 0 ? (
        <span className="muted">No priced holdings.</span>
      ) : (
        rows.map((s, i) => (
          <div key={s.label} style={{ marginBottom: 10 }}>
            <div className="row-split" style={{ marginBottom: 4 }}>
              <span style={{ fontWeight: 600 }}>{s.label}</span>
              <span className="muted">{fmtPct1(s.pct)}</span>
            </div>
            <div className="bar-track">
              <div
                className="bar-fill"
                style={{
                  width: `${Math.min(s.pct, 100)}%`,
                  background: BAR_COLORS[i % BAR_COLORS.length],
                }}
              />
            </div>
          </div>
        ))
      )}
    </div>
  );
}

function drawdownOption(r: RiskReport) {
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK },
      valueFormatter: (v: number | null) => (v == null ? "—" : `${Number(v).toFixed(2)}%`),
    },
    grid: { left: 56, right: 20, top: 16, bottom: 28 },
    xAxis: {
      type: "category",
      data: r.drawdown.map((d) => d.date),
      axisLine: { lineStyle: { color: LINE } },
      axisLabel: X_LABEL,
    },
    yAxis: {
      type: "value",
      max: 0,
      splitLine: { lineStyle: { color: GRID } },
      axisLabel: { color: INK_MUTED, formatter: (v: number) => `${v}%` },
    },
    series: [
      {
        name: "Drawdown",
        type: "line",
        data: r.drawdown.map((d) => d.dd_pct),
        showSymbol: false,
        lineStyle: { width: 1.5, color: DOWN },
        areaStyle: { color: RISK_AREA },
      },
    ],
  };
}

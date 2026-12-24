import type { TaxReport, TaxSale } from "../api/client";
import { fmtMoney, fmtNum, toneColor } from "../format";
import {
  daysText,
  heldTitle,
  partLabel,
  rowNote,
  saleNotes,
  sharesText,
  totalsLines,
} from "../tax";
import CollapsePanel from "./CollapsePanel";
import { Fold, Hint, StatCard } from "./ui";

/** The plain notice at the top of the page: what this is and what it does
 * not know. Always shown. */
export function TaxNotice() {
  return (
    <div className="warn-note tax-notice" role="note">
      <strong>What you gained and received, not the tax you owe.</strong> The app does not work out the tax. Check
      every figure against your broker&apos;s statement before you use it.
      <ul>
        <li>
          Repurchase rules are not checked: in some countries, if you bought the same shares shortly before or
          after selling them at a loss, that loss may not count yet.
        </li>
        <li>
          The tax withheld on dividends is not known to the app: dividends are shown as they were
          recorded.
        </li>
        <li>
          Amounts in another currency are converted at the rate of their own day. The Dashboard uses today&apos;s rate,
          so its figures can differ.
        </li>
      </ul>
    </div>
  );
}

export function TaxCards({ report }: { report: TaxReport }) {
  const t = report.totals;
  const ccy = report.currency;
  return (
    <div className="grid stat-cards tax-cards">
      <StatCard
        label="Net gain on sales"
        value={fmtMoney(t.sales.gain, ccy)}
        valueColor={toneColor(t.sales.gain)}
        sub={`${t.sales.counted} of ${t.sales.count} sale${t.sales.count === 1 ? "" : "s"} counted`}
      />
      <StatCard
        label="Dividends"
        value={fmtMoney(t.dividends.amount, ccy)}
        sub="as recorded"
      />
      <StatCard
        label="Interest & rewards"
        value={fmtMoney(t.interest.amount + t.rewards.amount, ccy)}
        sub={`${t.interest.count + t.rewards.count} payment${t.interest.count + t.rewards.count === 1 ? "" : "s"}`}
      />
      <StatCard
        label="Trade fees"
        value={fmtMoney(t.fees.amount, ccy)}
        sub="already in the gains"
      />
    </div>
  );
}

export function TaxTotals({ report }: { report: TaxReport }) {
  return (
    <CollapsePanel title="Totals" defaultOpen className="mt tax-totals">
      <Hint>
        Every amount is in {report.currency}, each converted at the stored exchange rate of its own
        date (a purchase at its date, a sale at its date, a dividend at its payment date). A total adds
        up the rounded figures in its table, so a spreadsheet sum of the CSV gives the same number.
        Rows with no stored rate are left out and named, never counted at 1:1.
      </Hint>
      <dl className="tax-lines">
        {totalsLines(report).map((line) => (
          <div key={line.label} className={"tax-line" + (line.info ? " info" : "")}>
            <dt>{line.label}</dt>
            <dd>{line.value}</dd>
            {line.note && <dd className="tax-line-note">{line.note}</dd>}
          </div>
        ))}
      </dl>
    </CollapsePanel>
  );
}

/** A money cell: the tax-currency figure, and the native one under it when
 * the sale is in another currency. */
function Money({
  value,
  native,
  currency,
  nativeCurrency,
  tone,
  unknown = "—",
}: {
  value: number | null;
  native: number | null;
  currency: string;
  nativeCurrency: string;
  tone?: boolean;
  unknown?: string;
}) {
  return (
    <>
      <span style={tone && value != null ? { color: toneColor(value) } : undefined}>
        {value == null ? unknown : fmtMoney(value, currency)}
      </span>
      {nativeCurrency !== currency && (
        <div className="tax-native">{native == null ? unknown : fmtMoney(native, nativeCurrency)}</div>
      )}
    </>
  );
}

function SaleRows({ sale, report }: { sale: TaxSale; report: TaxReport }) {
  const ccy = report.currency;
  const notes = saleNotes(sale, ccy);
  const showParts = sale.parts.length > 1;
  return (
    <>
      <tr className={"tax-sale" + (sale.counted ? "" : " left-out")}>
        <td className="ticker-cell">
          {sale.ticker}
          <div className="tax-sub">{sale.date}</div>
          {/* A phone has no Shares and Held columns: they go under the date. */}
          <div className="tax-sub show-sm">
            {sharesText(sale.quantity)} sh
            {sale.days_held != null && ` · ${daysText(sale.days_held)}`}
          </div>
        </td>
        <td className="num hide-sm">{sharesText(sale.quantity)}</td>
        <td className="num">
          <Money value={sale.proceeds_tax} native={sale.proceeds} currency={ccy} nativeCurrency={sale.currency} />
        </td>
        <td className="num">
          <Money value={sale.cost_tax} native={sale.cost} currency={ccy} nativeCurrency={sale.currency} />
        </td>
        <td className="num">
          <Money value={sale.gain_tax} native={sale.gain} currency={ccy} nativeCurrency={sale.currency} tone />
        </td>
        <td className="num hide-sm" title={heldTitle(sale, report.method)}>
          {sale.days_held != null ? daysText(sale.days_held) : sale.lots > 1 ? `${sale.lots} lots` : "—"}
        </td>
      </tr>
      {notes.length > 0 && (
        // Its own full-width row, so a long note never widens the Sale column
        // and pushes Gain off a phone's screen.
        <tr className="tax-notes">
          <td colSpan={6}>
            {notes.map((n) => (
              <div key={n} className="tax-flag">
                {n}
              </div>
            ))}
          </td>
        </tr>
      )}
      {showParts &&
        sale.parts.map((p, i) => (
          <tr key={i} className="tax-part">
            <td>
              <span className="tax-part-label">↳ {partLabel(p)}</span>
              <div className="tax-sub show-sm">
                {sharesText(p.quantity)} sh{p.days_held != null && ` · ${daysText(p.days_held)}`}
              </div>
            </td>
            <td className="num hide-sm">{sharesText(p.quantity)}</td>
            <td className="num">
              <Money value={p.proceeds_tax} native={p.proceeds} currency={ccy} nativeCurrency={sale.currency} />
            </td>
            <td className="num">
              <Money
                value={p.cost_tax}
                native={p.cost}
                currency={ccy}
                nativeCurrency={sale.currency}
                unknown={p.kind === "unmatched" ? "unknown" : "—"}
              />
            </td>
            <td className="num">
              <Money value={p.gain_tax} native={p.gain} currency={ccy} nativeCurrency={sale.currency} tone />
            </td>
            <td className="num hide-sm">{daysText(p.days_held)}</td>
          </tr>
        ))}
    </>
  );
}

export function TaxSales({ report }: { report: TaxReport }) {
  const n = report.sales.length;
  return (
    <CollapsePanel
      title={`Sales (${n})`}
      defaultOpen
      className="mt tax-sales"
    >
      <Hint>
        {report.method === "fifo" ? (
          <>
            First in, first out: each sale uses up your oldest purchases first. A sale that takes shares
            from several purchases has one line per purchase (a lot) under it, each with its own cost and
            days held. A buy fee is part of its lot&apos;s cost; a sell fee comes off the sale&apos;s
            proceeds, shared by quantity. An RSU lot costs its vest price.
          </>
        ) : (
          <>
            Average cost: a sale&apos;s cost is the average cost of all the shares held then, the way the
            Holdings page and the Transactions list count it. There are no lots, so the days held count
            from the shares&apos; average purchase date (weighted by quantity); the tooltip also gives the
            first purchase.
          </>
        )}{" "}
        Under each amount in {report.currency}, the same figure in the ticker&apos;s own currency: on
        average cost, that gain is the one the Transactions list shows.
      </Hint>
      {n === 0 ? (
        <div className="muted tax-empty">No sales in {report.year}.</div>
      ) : (
        <div className="table-wrap">
          <table className="tight tax-table">
            <thead>
              <tr>
                <th>Sale</th>
                <th className="num hide-sm">Shares</th>
                <th className="num">Proceeds</th>
                <th className="num">Cost</th>
                <th className="num">Gain</th>
                <th className="num hide-sm">Held</th>
              </tr>
            </thead>
            <tbody>
              {report.sales.map((s, i) => (
                <SaleRows key={s.transaction_id ?? `s${i}`} sale={s} report={report} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {report.splits.length > 0 && (
        <div className="muted small tax-splits">
          {report.splits.map((sp) => (
            <div key={`${sp.ticker}-${sp.date}`}>
              {sp.ticker}: the {sharesText(sp.trade_quantity)} shares{" "}
              {sp.trade_type === "SELL" ? "sold" : "added"} on {sp.trade_date} at {fmtNum(sp.trade_price, 4)}{" "}
              are read as the {sp.label} split of {sp.date}, not as a {sp.trade_type === "SELL" ? "sale" : "purchase"}.
            </div>
          ))}
        </div>
      )}
    </CollapsePanel>
  );
}

export function TaxDividends({ report }: { report: TaxReport }) {
  const ccy = report.currency;
  const payments = report.dividends.flatMap((d) => d.payments);
  return (
    <CollapsePanel title={`Dividends (${payments.length})`} defaultOpen className="mt tax-dividends">
      <Hint>
        The dividends you recorded in {report.year}, by ticker, each converted at the rate of its payment
        date. They are shown as recorded: a statement import usually brings the amount after tax, a
        confirmed suggestion the amount before tax. The tax withheld is not known to the app; your
        broker&apos;s statement has it.
      </Hint>
      {payments.length === 0 ? (
        <div className="muted tax-empty">No dividends recorded in {report.year}.</div>
      ) : (
        <>
          <div className="table-wrap">
            <table className="tight tax-table">
              <thead>
                <tr>
                  <th>Ticker</th>
                  <th className="num hide-sm">Payments</th>
                  <th className="num">Recorded</th>
                  <th className="num">In {ccy}</th>
                </tr>
              </thead>
              <tbody>
                {report.dividends.map((d) => (
                  <tr key={d.ticker}>
                    <td className="ticker-cell">
                      {d.ticker}
                      {d.left_out > 0 && (
                        <div className="tax-flag">
                          {d.left_out} payment{d.left_out === 1 ? "" : "s"} with no stored rate: left out
                        </div>
                      )}
                    </td>
                    <td className="num hide-sm">{d.count}</td>
                    <td className="num">{fmtMoney(d.amount, d.currency)}</td>
                    <td className="num">{fmtMoney(d.amount_tax, ccy)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Fold summary={`Each payment (${payments.length})`} className="tax-fold">
            <div className="table-wrap">
              <table className="tight tax-table">
                <thead>
                  <tr>
                    <th>Paid</th>
                    <th>Ticker</th>
                    <th className="num">Recorded</th>
                    <th className="num">In {ccy}</th>
                  </tr>
                </thead>
                <tbody>
                  {payments.map((p, i) => (
                    <tr key={p.transaction_id ?? `p${i}`}>
                      <td>{p.date}</td>
                      <td className="ticker-cell">{p.ticker}</td>
                      <td className="num">{fmtMoney(p.amount, p.currency)}</td>
                      <td className="num" title={rowNote(p.flags, p.currency, ccy) || undefined}>
                        {p.amount_tax == null ? "left out" : fmtMoney(p.amount_tax, ccy)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Fold>
        </>
      )}
    </CollapsePanel>
  );
}

export function TaxInterest({ report }: { report: TaxReport }) {
  const ccy = report.currency;
  const rows = report.interest;
  return (
    <CollapsePanel title={`Interest & rewards (${rows.length})`} defaultOpen={rows.length > 0} className="mt tax-interest">
      <Hint>
        The cash rows of kind interest or reward dated in {report.year}, each at its own date&apos;s rate.
        Deposits, withdrawals and currency exchanges are not income and are not listed.
      </Hint>
      {rows.length === 0 ? (
        <div className="muted tax-empty">No interest or rewards recorded in {report.year}.</div>
      ) : (
        <div className="table-wrap">
          <table className="tight tax-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Kind</th>
                <th className="num">Recorded</th>
                <th className="num">In {ccy}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={r.id ?? `i${i}`} title={r.notes || undefined}>
                  <td>{r.date}</td>
                  <td>{r.kind === "reward" ? "Reward" : "Interest"}</td>
                  <td className="num">{fmtMoney(r.amount, r.currency)}</td>
                  <td className="num" title={rowNote(r.flags, r.currency, ccy) || undefined}>
                    {r.amount_tax == null ? "left out" : fmtMoney(r.amount_tax, ccy)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </CollapsePanel>
  );
}

export function TaxFees({ report }: { report: TaxReport }) {
  const ccy = report.currency;
  const rows = report.fees;
  return (
    <CollapsePanel title={`Trade fees (${rows.length})`} className="mt tax-fees">
      <Hint>
        For information only. A buy fee is already in the cost of the shares it bought (it counts when
        those shares are sold); a sell fee already comes off the sale&apos;s proceeds. Do not deduct
        these again.
      </Hint>
      {rows.length === 0 ? (
        <div className="muted tax-empty">No trade fees in {report.year}.</div>
      ) : (
        <div className="table-wrap">
          <table className="tight tax-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Ticker</th>
                <th className="hide-sm">Type</th>
                <th className="num">Fee</th>
                <th className="num">In {ccy}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((f, i) => (
                <tr key={f.transaction_id ?? `f${i}`}>
                  <td>{f.date}</td>
                  <td className="ticker-cell">{f.ticker}</td>
                  <td className="hide-sm">{f.type}</td>
                  <td className="num">{fmtMoney(f.fees, f.currency)}</td>
                  <td className="num" title={rowNote(f.flags, f.currency, ccy) || undefined}>
                    {f.fees_tax == null ? "left out" : fmtMoney(f.fees_tax, ccy)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </CollapsePanel>
  );
}

/** The year in each currency, unconverted: what a statement in that
 * currency shows, and on average cost the gains of the Transactions list. */
export function TaxNative({ report }: { report: TaxReport }) {
  const rows = report.native_totals;
  if (rows.length === 0) return null;
  return (
    <CollapsePanel title="In each currency" className="mt tax-native-panel">
      <Hint>
        The same year without any conversion, one line per currency: compare it with a statement in that
        currency. On average cost the gains are the ones the Transactions list shows for these sales.
      </Hint>
      <div className="table-wrap">
        <table className="tight tax-table">
          <thead>
            <tr>
              <th>Currency</th>
              <th className="num hide-sm">Sales</th>
              <th className="num">Gain</th>
              <th className="num">Dividends</th>
              <th className="num hide-sm">Interest &amp; rewards</th>
              <th className="num hide-sm">Fees</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.currency}>
                <td className="ticker-cell">{r.currency}</td>
                <td className="num hide-sm">{r.sales}</td>
                <td className="num" style={{ color: toneColor(r.gain) }}>
                  {fmtMoney(r.gain, r.currency)}
                </td>
                <td className="num">{fmtMoney(r.dividends, r.currency)}</td>
                <td className="num hide-sm">{fmtMoney(r.interest + r.rewards, r.currency)}</td>
                <td className="num hide-sm">{fmtMoney(r.fees, r.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </CollapsePanel>
  );
}

/** Everything under the pickers, for one report. */
export function TaxBody({ report }: { report: TaxReport }) {
  return (
    <>
      <TaxCards report={report} />
      <TaxTotals report={report} />
      <TaxSales report={report} />
      <TaxDividends report={report} />
      <TaxInterest report={report} />
      <TaxFees report={report} />
      <TaxNative report={report} />
    </>
  );
}

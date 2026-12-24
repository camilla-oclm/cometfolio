import { researchPath } from "../globalSearch";
import ConductPanel from "../components/ConductPanel";
import PlaybookPanel from "../components/PlaybookPanel";
import { FormEvent, Fragment, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { api, Holding, OpenOrderRow, SplitOffer, SplitOffers, SplitResult, Transaction, TxType } from "../api/client";
import DividendsToConfirm from "../components/DividendsPanel";
import IncomePanel from "../components/IncomePanel";
import SplitOfferBox from "../components/SplitOffer";
import { splitOfferLine } from "../income";
import { isOversellError, isVeryOldDate } from "../txRules";
import {
  PAGE_SIZE,
  TX_TYPES,
  TxFilter,
  countLine,
  filterTransactions,
  isFiltered,
  pageRows,
  parseTxFilter,
  txYears,
  writeTxFilter,
} from "../txFilter";
import { TradeSlotsChip } from "../components/CallActions";
import { useFetch, useReloadOn } from "../hooks/useFetch";
import { useSort } from "../hooks/useSort";
import {
  fmtDayStamp,
  fmtMoney,
  fmtNum,
  fmtPct,
  fmtPct1,
  fmtSplit,
  getBaseCurrency,
  todayLocalISO,
  toneColor,
} from "../format";
import { AsOf, Field, EmptyState, ErrorNote, extendedKind, extendedTag, Fold, Hint, Pct, PriceCell, SortTh, Spinner } from "../components/ui";
import CollapsePanel from "../components/CollapsePanel";
import ImportCsv from "../components/ImportCsv";
import TickerDatalist from "../components/TickerDatalist";
import TickerInput from "../components/TickerInput";
import ColumnChooser, { columnView, useColumnChoice, usePhoneColumns } from "../components/ColumnChooser";
import PhoneFold from "../components/PhoneFold";
import { ColumnDef, browserStorage } from "../columnChoice";
import { HOLDINGS_PHONE } from "../phoneColumns";
import { GROUP_MODES, GroupMode, HoldingGroup, groupHoldings, loadGroupMode, saveGroupMode } from "../holdingGroups";
import { deleteWithUndo, useHiddenIds, useVisible } from "../hooks/useDeletes";
import { withoutHidden } from "../pendingDeletes";
import { ThemeChip, ThemePicker, ThemesState, useThemes } from "../components/Themes";

const HOLDING_COLUMNS: ColumnDef[] = [
  { key: "ticker", label: "Ticker", locked: true },
  { key: "name", label: "Name" },
  { key: "qty", label: "Qty" },
  { key: "avg", label: "Avg cost" },
  { key: "price", label: "Price" },
  { key: "day", label: "Day" },
  { key: "w1", label: "1 week", defaultOn: false },
  { key: "m1", label: "1 month", defaultOn: false },
  { key: "ytd", label: "Year to date", defaultOn: false },
  { key: "value", label: "Value" },
  { key: "pnl", label: "Unrealized P&L" },
  { key: "xirr", label: "XIRR" },
  { key: "weight", label: "Weight" },
];

const PRICE_MOVE_TIP = (span: string) =>
  `The share's price change over ${span}, from stored closes (adjusted for splits, and usually for dividends). Not your return: no currency effect, and it ignores when you bought. A dash means the stored history is stale or too short.`;

/** The subtotal row that opens each group: value, P&L and weight sit in
 * their own columns; a phone, which hides Value and Weight, gets them under
 * the name. */
function GroupRow({
  group,
  show,
  cls,
}: {
  group: HoldingGroup<Holding>;
  show: (key: string) => boolean;
  cls: (key: string, extra?: string) => string | undefined;
}) {
  const s = group.subtotal;
  return (
    <tr className="group-row">
      <td className="ticker-cell">
        <strong>{group.label}</strong> <span className="muted">· {group.rows.length}</span>
        <div className="show-sm muted" style={{ fontSize: 11, fontWeight: 400 }}>
          {fmtMoney(s.value)} · {fmtPct1(s.weight)}
        </div>
      </td>
      {show("name") && <td className={cls("name")} />}
      {show("qty") && <td className={cls("qty")} />}
      {show("avg") && <td className={cls("avg")} />}
      {show("price") && <td className={cls("price")} />}
      {show("day") && <td className={cls("day")} />}
      {show("w1") && <td className={cls("w1")} />}
      {show("m1") && <td className={cls("m1")} />}
      {show("ytd") && <td className={cls("ytd")} />}
      {show("value") && <td className={cls("value", "num")}>{fmtMoney(s.value)}</td>}
      {show("pnl") && (
        <td className={cls("pnl", "num")} style={{ color: toneColor(s.pnl) }}>
          {fmtMoney(s.pnl)}{" "}
          <span className="pnl-pct" style={{ fontSize: 12 }}>
            ({fmtPct(s.pnlPct)})
          </span>
        </td>
      )}
      {show("xirr") && <td className={cls("xirr")} />}
      {show("weight") && <td className={cls("weight", "num")}>{fmtPct1(s.weight)}</td>}
    </tr>
  );
}

export default function Portfolio() {
  const holdings = useFetch(() => api.holdings(), []);
  const transactions = useFetch(() => api.transactions(), []);
  // Stage 9: worked out from Yahoo's stored history, no network on read.
  const splitOffers = useFetch(() => api.splitOffers(), []);
  const dividendSuggestions = useFetch(() => api.dividendSuggestions(), []);
  const income = useFetch(() => api.income(), []);
  const offersByTicker = useMemo(() => {
    const map = new Map<string, SplitOffer[]>();
    for (const o of splitOffers.data?.offers ?? []) {
      if (!o.held) continue;
      map.set(o.ticker, [...(map.get(o.ticker) ?? []), o]);
    }
    return map;
  }, [splitOffers.data]);
  const soldOffers = (splitOffers.data?.offers ?? []).filter((o) => !o.held);
  // The investor's themes: a chip under each ticker, the picker in ▸.
  const themes = useThemes();
  const holdingsSort = useSort(holdings.data);
  // The Transactions filter lives in the address (review F1): a reload or a
  // shared link keeps it. `replace`, so typing does not fill the history.
  const [params, setParams] = useSearchParams();
  const filter = useMemo(() => parseTxFilter(params), [params]);
  const filterKey = `${filter.ticker}|${filter.type}|${filter.year}`;
  const setFilter = (patch: Partial<TxFilter>) =>
    setParams(writeTxFilter(params, { ...filter, ...patch }), { replace: true });
  // Pages of 50 shown; a new filter starts again at the first page.
  const [paging, setPaging] = useState({ key: filterKey, pages: 1 });
  const pages = paging.key === filterKey ? paging.pages : 1;
  // A delete waiting for its 6 seconds (F6) keeps the row hidden, even across a refetch.
  const hiddenTx = useHiddenIds("transaction");
  const allTx = useMemo(
    () => (transactions.data ? withoutHidden(transactions.data, hiddenTx) : transactions.data),
    [transactions.data, hiddenTx],
  );
  const matching = useMemo(() => filterTransactions(allTx ?? [], filter), [allTx, filter]);
  const years = useMemo(() => txYears(allTx ?? []), [allTx]);
  const txSort = useSort(transactions.data ? matching : transactions.data, {
    // The Amount column shows the money moved, not the per-share price.
    amount: (t) => (t.type === "DIVIDEND" ? t.price : t.quantity * t.price),
  });
  const [editing, setEditing] = useState<Transaction | null>(null);
  // A ✓-filled order handing its ticker/side/quantity to the add form —
  // the price is typed from the broker confirmation.
  const [draft, setDraft] = useState<(Partial<Transaction> & { orderId: number }) | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  // Row-action failures (e.g. delete) — surfaced above the transactions table
  // instead of dying as an unhandled rejection.
  const [actionError, setActionError] = useState<string | null>(null);
  // The last applied split, reported inline in that ticker's ▸ panel. Page
  // state, not the form's: a successful apply reloads the holdings table,
  // which remounts the panel — anything kept inside it would vanish with
  // the very counts it should show.
  const [lastSplit, setLastSplit] = useState<SplitResult | null>(null);
  const navigate = useNavigate();
  const shownTx = pageRows(txSort.rows, pages);

  // The open-orders panel owns its own fetch; bump this so a saved fill
  // (which resolves an order server-side) shows up without a page reload.
  const [ordersVersion, setOrdersVersion] = useState(0);
  const reloadAll = () => {
    holdings.reload();
    transactions.reload();
    setOrdersVersion((v) => v + 1);
    reloadDividends();
  };
  // A recorded, deleted or edited dividend, an applied split: the
  // suggestions, the income and the offers all move with it.
  const reloadDividends = () => {
    splitOffers.reload();
    dividendSuggestions.reload();
    income.reload();
  };
  const onSplitApplied = (result: SplitResult) => {
    setLastSplit(result);
    reloadAll();
  };

  // Edit and delete for a transaction row: the last column on wide screens,
  // under the ticker on phones (review C5).
  const txActions = (t: Transaction) => (
    <>
      <button
        className="danger"
        title="Edit transaction"
        aria-label={`Edit the ${t.type} of ${t.ticker}`}
        onClick={() => {
          setEditing(t);
          // The editor lives between Holdings and this table now — scroll
          // to it, not to the page top.
          document.querySelector(".tx-editor")?.scrollIntoView({ behavior: "smooth" });
        }}
      >
        ✎
      </button>
      <button
        className="danger"
        title="Delete transaction"
        aria-label={`Delete the ${t.type} of ${t.ticker}`}
        onClick={() => {
          setActionError(null);
          deleteWithUndo({
            kind: "transaction",
            id: t.id,
            label: `${t.type} of ${t.ticker}`,
            path: `/api/portfolio/transactions/${t.id}`,
            onSent: reloadAll,
            onError: setActionError,
          });
        }}
      >
        ✕
      </button>
    </>
  );

  // The Holdings table: its columns (F4), the grouping and one row.
  const cols = useColumnChoice("portfolio.holdings.columns", HOLDING_COLUMNS);
  const phoneCols = usePhoneColumns(HOLDINGS_PHONE);
  const { show, cls } = columnView(cols, phoneCols);
  const shownCount = HOLDING_COLUMNS.filter((c) => show(c.key)).length;
  const [groupMode, setGroupModeState] = useState<GroupMode>(() => loadGroupMode(browserStorage()));
  const setGroupMode = (m: GroupMode) => {
    setGroupModeState(m);
    saveGroupMode(browserStorage(), m);
  };
  const groups =
    groupMode === "none"
      ? null
      : groupHoldings(holdingsSort.rows, groupMode, (t) => themes.byTicker.get(t)?.name);

  const renderHolding = (h: Holding) => (
                  <Fragment key={h.ticker}>
                  <tr
                    className="clickable"
                    title="Open research"
                    onClick={() => navigate(researchPath(h.ticker))}
                  >
                    <td className="ticker-cell" style={{ whiteSpace: "nowrap" }}>
                      <button
                        className="ghost row-expander"
                        aria-expanded={expanded === h.ticker}
                        title={expanded === h.ticker ? "Hide position details" : "Position details"}
                        onClick={(e) => {
                          e.stopPropagation();
                          setExpanded(expanded === h.ticker ? null : h.ticker);
                        }}
                      >
                        {expanded === h.ticker ? "▾" : "▸"}
                      </button>
                      <span style={{ display: "inline-block", verticalAlign: "middle" }}>
                        {h.ticker}
                        {/* Phones drop the chip — the price's € / £ symbol
                            already names the native currency. */}
                        {h.currency !== getBaseCurrency() && (
                          <span className="ccy-tag hide-sm">{h.currency}</span>
                        )}
                        {/* Phones hide the Qty column; keep the position size
                            visible at a glance without expanding. */}
                        <div className="show-sm muted" style={{ fontSize: 11, fontWeight: 400 }}>
                          × {fmtNum(h.quantity, 4)}
                        </div>
                        {themes.byTicker.get(h.ticker) && (
                          <span className="ticker-theme flush">
                            <ThemeChip theme={themes.byTicker.get(h.ticker)!} />
                          </span>
                        )}
                      </span>
                    </td>
                    {show("name") && <td className={cls("name", "name-cell")}>{h.name || "—"}</td>}
                    {show("qty") && <td className={cls("qty", "num")}>{fmtNum(h.quantity, 4)}</td>}
                    {show("avg") && <td className={cls("avg", "num")}>{fmtMoney(h.avg_cost, h.currency)}</td>}
                    {show("price") && (
                      <td className={cls("price", "num price-cell")}>
                        <PriceCell
                          price={h.last_price}
                          currency={h.currency}
                          close={h.last_close}
                          kind={extendedKind(h)}
                          showClose
                        />
                      </td>
                    )}
                    {show("day") && (
                      <td className={cls("day", "num")}>
                        <Pct value={h.day_change_pct} />
                      </td>
                    )}
                    {show("w1") && (
                      <td className={cls("w1", "num")}>
                        <Pct value={h.return_1w} />
                      </td>
                    )}
                    {show("m1") && (
                      <td className={cls("m1", "num")}>
                        <Pct value={h.return_1m} />
                      </td>
                    )}
                    {show("ytd") && (
                      <td className={cls("ytd", "num")}>
                        <Pct value={h.return_ytd} />
                      </td>
                    )}
                    {show("value") && <td className={cls("value", "num")}>{fmtMoney(h.market_value)}</td>}
                    {show("pnl") && (
                      <td className={cls("pnl", "num")} style={{ color: toneColor(h.unrealized_pnl) }}>
                        {fmtMoney(h.unrealized_pnl)}{" "}
                        <span className="pnl-pct" style={{ fontSize: 12 }}>
                          ({fmtPct(h.unrealized_pnl_pct)})
                        </span>
                        {h.fx_pnl != null && Math.abs(h.fx_pnl) >= 0.005 && (
                          <div className="muted hide-sm" style={{ fontSize: 11 }}>
                            price {fmtMoney(h.price_pnl)} · FX {fmtMoney(h.fx_pnl)}
                          </div>
                        )}
                      </td>
                    )}
                    {show("xirr") && (
                      <td
                        className={cls("xirr", "num")}
                        title={
                          h.xirr_annualized
                            ? "Money-weighted return, annualized"
                            : "Money-weighted return since the position was opened (held under a year — not annualized)"
                        }
                      >
                        <Pct value={h.xirr_pct} />
                        {h.xirr_annualized && (
                          <span className="muted" style={{ fontSize: 11 }}> p.a.</span>
                        )}
                      </td>
                    )}
                    {show("weight") && <td className={cls("weight", "num")}>{fmtPct1(h.weight_pct)}</td>}
                  </tr>
                  {(offersByTicker.get(h.ticker) ?? []).map((o) => (
                    <tr key={`split-${o.date}-${o.ratio}`} className="split-offer-row">
                      <td colSpan={shownCount}>
                        <div className="split-offer-sticky">
                          <SplitOfferBox
                            offer={o}
                            onApplied={onSplitApplied}
                            onDismissed={() => splitOffers.reload()}
                          />
                        </div>
                      </td>
                    </tr>
                  ))}
                  {expanded === h.ticker && (
                    <tr>
                      <td colSpan={shownCount} style={{ background: "var(--panel-2, transparent)" }}>
                        {/* Sticky-left so the panel stays put (and readable)
                            even when the table is scrolled horizontally. */}
                        <div
                          style={{
                            position: "sticky",
                            left: 0,
                            maxWidth: "min(900px, calc(100vw - 72px))",
                            // The table's cells are nowrap; the panel is
                            // prose — restore wrapping for its subtree.
                            whiteSpace: "normal",
                          }}
                        >
                          <HoldingDetails
                            h={h}
                            themes={themes}
                            onError={setActionError}
                            lastSplit={lastSplit?.ticker === h.ticker ? lastSplit : null}
                            onSplit={onSplitApplied}
                            dismissedSplits={(splitOffers.data?.dismissed ?? []).filter(
                              (d) => d.ticker === h.ticker
                            )}
                            onSplitRestored={() => splitOffers.reload()}
                          />
                        </div>
                      </td>
                    </tr>
                  )}
                  </Fragment>
  );

  return (
    <>
      <h1 className="page-title">Portfolio</h1>
      <p className="page-sub">
        <span className="hide-sm">
          Record buys, sells, dividends and RSU grants; holdings update automatically.
        </span>
        <AsOf at={holdings.updatedAt} />
      </p>

      <div className="panel">
        <div className="row-split">
          <h3>Holdings</h3>
          <div className="holdings-tools">
            <label className="group-pick">
              <span className="muted">Group by</span>
              <select
                aria-label="Group holdings by"
                value={groupMode}
                onChange={(e) => setGroupMode(e.target.value as GroupMode)}
              >
                {GROUP_MODES.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label}
                  </option>
                ))}
              </select>
            </label>
            <ColumnChooser cols={HOLDING_COLUMNS} choice={cols} phone={phoneCols} />
          </div>
        </div>
        {holdings.error && <ErrorNote message={holdings.error} />}
        {!holdings.data ? (
          !holdings.error && <Spinner />
        ) : holdings.data.length === 0 ? (
          <EmptyState icon="🗂️" title="No open positions">
            Add a BUY transaction below to start tracking.
          </EmptyState>
        ) : (
          <div className="table-wrap">
            <table className="tight">
              <thead>
                <tr>
                  <SortTh label="Ticker" k="ticker" sort={holdingsSort} />
                  {show("name") && <SortTh label="Name" k="name" sort={holdingsSort} className={cls("name")} />}
                  {show("qty") && <SortTh label="Qty" k="quantity" sort={holdingsSort} num className={cls("qty")} />}
                  {show("avg") && <SortTh label="Avg cost" k="avg_cost" sort={holdingsSort} num className={cls("avg")} />}
                  {show("price") && <SortTh className={cls("price")} label="Price" k="last_price" sort={holdingsSort} num />}
                  {show("day") && <SortTh className={cls("day")} label="Day" k="day_change_pct" sort={holdingsSort} num />}
                  {show("w1") && (
                    <SortTh label="1W" k="return_1w" sort={holdingsSort} num className={cls("w1")} title={PRICE_MOVE_TIP("1 week")} />
                  )}
                  {show("m1") && (
                    <SortTh label="1M" k="return_1m" sort={holdingsSort} num className={cls("m1")} title={PRICE_MOVE_TIP("1 month")} />
                  )}
                  {show("ytd") && (
                    <SortTh label="YTD" k="return_ytd" sort={holdingsSort} num className={cls("ytd")} title={PRICE_MOVE_TIP("the year to date")} />
                  )}
                  {/* The last close and the Pre/AH move sit under the price
                      (2026-11-14 review C1), so the money columns stay in view. */}
                  {show("value") && <SortTh label="Value" k="market_value" sort={holdingsSort} num className={cls("value")} />}
                  {show("pnl") && (
                    <SortTh
                      label={
                        <>
                          <span className="hide-sm">Unrealized </span>P&L
                        </>
                      }
                      k="unrealized_pnl"
                      sort={holdingsSort}
                      num
                      className={cls("pnl")}
                    />
                  )}
                  {show("xirr") && <SortTh label="XIRR" k="xirr_pct" sort={holdingsSort} num className={cls("xirr")} />}
                  {show("weight") && <SortTh label="Weight" k="weight_pct" sort={holdingsSort} num className={cls("weight")} />}
                </tr>
              </thead>
              <tbody>
                {groups
                  ? groups.map((g) => (
                      <Fragment key={g.key}>
                        <GroupRow group={g} show={show} cls={cls} />
                        {g.rows.map(renderHolding)}
                      </Fragment>
                    ))
                  : holdingsSort.rows.map(renderHolding)}
              </tbody>
            </table>
          </div>
        )}
        {soldOffers.length > 0 && (
          <Fold
            className="small"
            summary={
              <span className="muted">
                Splits to check on names you no longer hold ({soldOffers.length})
              </span>
            }
          >
            {soldOffers.map((o) => (
              <SplitOfferBox
                key={`${o.ticker}-${o.date}-${o.ratio}`}
                offer={o}
                onApplied={onSplitApplied}
                onDismissed={() => splitOffers.reload()}
              />
            ))}
          </Fold>
        )}
      </div>

      <DividendsToConfirm data={dividendSuggestions.data} onChanged={reloadAll} />

      <OpenOrdersPanel
        version={ordersVersion}
        onFilled={(o) => {
          setEditing(null);
          setDraft({
            // orderId keys the form remount: two ✓s on same-ticker+side
            // orders must not silently reuse the first order's fields.
            orderId: o.id,
            ticker: o.ticker,
            type: o.side as TxType,
            quantity: o.quantity,
            notes: `${o.order_type} order fill`,
          });
          document.querySelector(".tx-editor")?.scrollIntoView({ behavior: "smooth" });
        }}
      />

      <IncomePanel
        report={income.data}
        loading={income.loading}
        error={income.error}
        suggestions={dividendSuggestions.data}
        onChanged={reloadDividends}
      />

      <PlaybookPanel />

      <ConductPanel />

      <CollapsePanel
        className="mt tx-editor"
        title={
          editing
            ? `Edit ${editing.type} · ${editing.ticker}`
            : draft
              ? `Record the fill · ${draft.type} ${draft.quantity} ${draft.ticker}`
              : "Add transaction"
        }
        openWhen={!!editing || !!draft}
      >
        {draft && (
          <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
            Enter the price (and fees) from the broker confirmation and hit
            Add. That updates the position, marks this order filled and links
            it.
          </div>
        )}
        <TransactionForm
          key={editing?.id ?? (draft ? `fill-${draft.orderId}` : "new")}
          initial={editing}
          draft={draft}
          onSaved={() => {
            setEditing(null);
            setDraft(null);
            reloadAll();
          }}
          onCancel={editing ? () => setEditing(null) : draft ? () => setDraft(null) : undefined}
        />
      </CollapsePanel>

      <ImportCsv onImported={reloadAll} />

      <CollapsePanel
        className="mt"
        title={`Transactions${allTx ? ` (${allTx.length})` : ""}`}
        actions={
          <a className="muted" style={{ fontSize: 12 }} href="/api/portfolio/export.csv" download>
            ⬇ Export CSV
          </a>
        }
      >
        {actionError && <ErrorNote message={actionError} />}
        {transactions.error && <ErrorNote message={transactions.error} />}
        {!transactions.data ? (
          !transactions.error && <Spinner />
        ) : (allTx ?? []).length === 0 ? (
          <EmptyState icon="🧾" title="No transactions yet" />
        ) : (
          <>
          <div className="tx-filter" role="group" aria-label="Filter the transactions">
            <Field label="Ticker">
              <input
                type="search"
                placeholder="any"
                autoComplete="off"
                value={filter.ticker}
                onChange={(e) => setFilter({ ticker: e.target.value })}
                style={{ width: 110 }}
              />
            </Field>
            <Field label="Type">
              <select value={filter.type} onChange={(e) => setFilter({ type: e.target.value })}>
                <option value="">All</option>
                {TX_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Year">
              <select value={filter.year} onChange={(e) => setFilter({ year: e.target.value })}>
                <option value="">All</option>
                {years.map((y) => (
                  <option key={y} value={y}>
                    {y}
                  </option>
                ))}
              </select>
            </Field>
            {isFiltered(filter) && (
              <button
                type="button"
                className="ghost"
                onClick={() => setFilter({ ticker: "", type: "", year: "" })}
              >
                Clear
              </button>
            )}
            <span className="muted tx-count" role="status">
              {countLine(shownTx.length, matching.length, (allTx ?? []).length)}
            </span>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <SortTh label="Date" k="date" sort={txSort} />
                  <SortTh label="Ticker" k="ticker" sort={txSort} />
                  <SortTh label="Type" k="type" sort={txSort} />
                  <SortTh label="Qty" k="quantity" sort={txSort} num className="hide-sm" />
                  <SortTh label="Amount" k="amount" sort={txSort} num />
                  <SortTh label="Fees" k="fees" sort={txSort} num className="hide-sm" />
                  <SortTh label="Notes" k="notes" sort={txSort} className="hide-sm" />
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {shownTx.map((t) => (
                  <tr key={t.id}>
                    <td title={t.date}>
                      <span className="hide-sm">{t.date}</span>
                      {/* Phones drop the year — the table sorts newest-first
                          and the full date is one tap away (title). */}
                      <span className="show-sm">{t.date.slice(5)}</span>
                    </td>
                    <td className="ticker-cell">
                      {t.ticker}
                      {/* Phones: edit and delete sit under the ticker, in reach
                          without a sideways scroll (review C5); the last
                          column is for wide screens. */}
                      <div className="show-sm tx-phone-actions">{txActions(t)}</div>
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          t.type === "BUY" ? "bullish" : t.type === "SELL" ? "bearish" : "neutral"
                        }`}
                      >
                        {t.type}
                      </span>
                      {t.oversold_by != null && (
                        <span
                          className="oversold-flag"
                          style={{ marginLeft: 4 }}
                          title={`Sells ${fmtNum(t.oversold_by, 4)} more than the position recorded at that point: are earlier buys missing from the log?`}
                        >
                          ⚠
                        </span>
                      )}
                      {t.advice_call_id != null && (
                        <span
                          className="muted"
                          style={{ marginLeft: 4 }}
                          title={`Recorded from the advisor's call #${t.advice_call_id} — the scorecard reads it as acting on that call`}
                        >
                          🎯
                        </span>
                      )}
                    </td>
                    <td className="num hide-sm">{t.type === "DIVIDEND" ? "—" : fmtNum(t.quantity, 4)}</td>
                    <td className="num">
                      {/* The true money moved, in the ticker's own currency
                          (the old cell showed the per-share PRICE labeled
                          "Amount" at phone width, with a hardcoded $). */}
                      {fmtMoney(
                        t.type === "DIVIDEND" ? t.price : t.quantity * t.price,
                        t.currency
                      )}
                      {t.type !== "DIVIDEND" && (
                        <span className="muted hide-sm" style={{ fontSize: 11 }}>
                          {" "}
                          @ {fmtMoney(t.price, t.currency)}
                        </span>
                      )}
                      {t.realized_pnl != null && (
                        <div
                          style={{ fontSize: 11, color: toneColor(t.realized_pnl) }}
                          title="This sale's realized P&L against the average cost it removed"
                        >
                          {fmtMoney(t.realized_pnl, t.currency)} ·{" "}
                          {fmtPct(t.realized_pnl_pct)}
                        </div>
                      )}
                      {t.since_pct != null && (
                        <div
                          style={{ fontSize: 11, color: toneColor(t.since_pct) }}
                          title="Price move from this purchase to the last stored close — an entry-quality stat, not accounting P&L"
                        >
                          {fmtPct(t.since_pct)} since
                        </div>
                      )}
                    </td>
                    <td className="num hide-sm">{fmtMoney(t.fees, t.currency)}</td>
                    <td className="name-cell hide-sm">{t.notes || ""}</td>
                    <td className="hide-sm" style={{ whiteSpace: "nowrap" }}>
                      {txActions(t)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {matching.length === 0 && (
            <div className="muted" style={{ padding: "10px 2px", fontSize: 13 }}>
              Nothing matches this filter.
            </div>
          )}
          {shownTx.length < matching.length && (
            <div className="tx-more">
              <button
                type="button"
                className="ghost"
                onClick={() => setPaging({ key: filterKey, pages: pages + 1 })}
              >
                Show {Math.min(PAGE_SIZE, matching.length - shownTx.length)} more
              </button>
            </div>
          )}
          </>
        )}
      </CollapsePanel>
    </>
  );
}

/** Expanded-row position details. On phones the show-sm pairs stand in for
 * the hidden table columns (name, qty, avg cost, XIRR, weight); cost basis
 * and sector aren't table columns at all, so they show at every width. */
/** Resting broker orders, recorded by hand so the app — and the advisor —
 * knows what's already in motion. Recording the matching transaction marks
 * the single open order on that ticker+side filled automatically; the ✓/✕
 * actions are for reconciling by hand. */
function OpenOrdersPanel({
  onFilled,
  version = 0,
}: {
  onFilled?: (o: OpenOrderRow) => void;
  version?: number;
}) {
  const orders = useFetch(() => api.orders(), []);
  // The free-trade counter rides the same version: a fill or a new order
  // moves it (null until a budget is set in Settings).
  const slots = useFetch(() => api.tradeSlots(), []);
  useReloadOn(version, orders.reload);
  useReloadOn(version, slots.reload);
  // The add form folds behind this <details> so the panel opens at the data
  // (on a phone the open form alone was two screens tall); a successful add
  // closes it again.
  const addRef = useRef<HTMLDetailsElement | null>(null);
  const today = todayLocalISO();
  const [ticker, setTicker] = useState("");
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [orderType, setOrderType] = useState<"limit" | "stop" | "market">("limit");
  const [quantity, setQuantity] = useState("");
  const [limitPrice, setLimitPrice] = useState("");
  const [placedAt, setPlacedAt] = useState(today);
  const [notes, setNotes] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const rows = useVisible("order", orders.data ?? []);
  const open = rows.filter((o) => o.status === "open");
  const resolved = rows.filter((o) => o.status !== "open");

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      await api.createOrder({
        ticker: ticker.trim().toUpperCase(),
        side,
        order_type: orderType,
        quantity: Number(quantity),
        limit_price: orderType === "market" ? null : Number(limitPrice),
        placed_at: placedAt,
        notes,
      });
      setTicker("");
      setQuantity("");
      setLimitPrice("");
      setNotes("");
      if (addRef.current) addRef.current.open = false;
      orders.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function act(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      orders.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  // Hidden at once; sent after the toast's 6 seconds (or when the page is left).
  function removeOrder(o: OpenOrderRow) {
    setError(null);
    deleteWithUndo({
      kind: "order",
      id: o.id,
      label: `order ${describe(o)}`,
      path: `/api/orders/${o.id}`,
      onSent: () => orders.reload(),
      onError: setError,
    });
  }

  function describe(o: OpenOrderRow) {
    const at = o.limit_price != null ? `@ ${fmtNum(o.limit_price)} ${o.currency}` : "@ market open";
    return `${o.side} ${o.order_type} ${o.quantity} ${o.ticker} ${at}`;
  }

  return (
    <PhoneFold
      className="orders-panel"
      title="Open orders"
      note={orders.data ? open.length || "none" : undefined}
      aside={<TradeSlotsChip slots={slots.data} />}
      open={open.length > 0}
    >
      <Hint>
        Resting limit/stop/market orders at your broker — a market order executes at whatever
        the next open trades at. The advisor sees these in every digest, and a call backed by
        one counts as acted on. Recording the matching transaction marks the order filled by
        itself.
        {slots.data &&
          " The trade-slot counter is the broker's commission-free allowance from Settings: recorded trades use it up, each resting order will use one more when it fills."}
      </Hint>

      <details ref={addRef} style={{ marginTop: 8 }}>
        <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
          ＋ Add order
        </summary>
      <form onSubmit={submit} style={{ marginTop: 10 }}>
        <div className="form-row">
          <Field label="Ticker">
            <input
              required
              list="order-tickers"
              placeholder="e.g. ENEL.MI"
              value={ticker}
              onChange={(e) => setTicker(e.target.value)}
              style={{ width: 120 }}
            />
            <TickerDatalist id="order-tickers" />
          </Field>
          <Field label="Side">
            <select value={side} onChange={(e) => setSide(e.target.value as "BUY" | "SELL")}>
              <option value="BUY">Buy</option>
              <option value="SELL">Sell</option>
            </select>
          </Field>
          <Field label="Type">
            <select
              value={orderType}
              onChange={(e) => setOrderType(e.target.value as "limit" | "stop" | "market")}
              title="Limit fills on the favourable side (buy below / sell above); a stop triggers on the unfavourable one; a market order takes whatever the next open trades at"
            >
              <option value="limit">Limit</option>
              <option value="stop">Stop</option>
              <option value="market">Market (at open)</option>
            </select>
          </Field>
          <Field label="Quantity">
            <input
              required
              type="number"
              step="any"
              min="0"
              placeholder="Shares"
              value={quantity}
              onChange={(e) => setQuantity(e.target.value)}
              style={{ width: 100 }}
            />
          </Field>
          {orderType !== "market" && (
            <Field label={orderType === "stop" ? "Trigger price" : "Limit price"}>
              <input
                required
                type="number"
                step="any"
                min="0"
                placeholder="Per share"
                value={limitPrice}
                onChange={(e) => setLimitPrice(e.target.value)}
                style={{ width: 110 }}
              />
            </Field>
          )}
          <Field label="Placed">
            <input
              type="date"
              required
              value={placedAt}
              max={today}
              onChange={(e) => setPlacedAt(e.target.value)}
            />
          </Field>
          <Field label="Notes" style={{ flex: 1, minWidth: 140 }}>
            <input
              placeholder="Optional"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              style={{ width: "100%" }}
            />
          </Field>
          <div className="field">
            <label>&nbsp;</label>
            <button type="submit" disabled={saving}>
              {saving ? "Saving…" : "Add order"}
            </button>
          </div>
        </div>
      </form>
      </details>
      {error && <ErrorNote message={error} />}
      {orders.error && <ErrorNote message={orders.error} />}

      {!orders.data ? (
        !orders.error && <Spinner />
      ) : open.length === 0 ? (
        <div className="muted" style={{ fontSize: 13, marginTop: 8 }}>
          No orders resting.
        </div>
      ) : (
        <div className="table-wrap" style={{ marginTop: 8 }}>
          <table>
            <thead>
              <tr>
                <th>Order</th>
                <th className="num hide-sm">Last</th>
                <th className="num hide-sm">To trigger</th>
                <th className="hide-sm">Placed</th>
                <th className="hide-sm">Notes</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {open.map((o) => (
                <tr key={o.id}>
                  <td style={{ whiteSpace: "normal" }}>
                    <strong>{o.side === "BUY" ? "🟢" : "🔴"} {describe(o)}</strong>
                    {o.crossed && (
                      <span
                        className="badge"
                        style={{ marginLeft: 6 }}
                        title={
                          o.order_type === "market"
                            ? "The market has opened since this order was placed — it will have executed at/near the open; reconcile and mark it filled"
                            : "The market has traded through this trigger — the broker has likely executed; reconcile and mark it filled"
                        }
                      >
                        {o.order_type === "market" ? "⚡ opened" : "⚡ at trigger"}
                      </span>
                    )}
                    {/* The phone folds the hidden columns under the order
                        (2026-09-09 review F10): a third column was clipped
                        at the screen's edge. */}
                    <div className="show-sm small muted" style={{ marginTop: 3 }}>
                      {[
                        o.last_price != null ? `last ${fmtNum(o.last_price)}` : null,
                        o.order_type === "market"
                          ? "fills at the open"
                          : o.distance_pct != null
                            ? `${fmtPct1(o.distance_pct)} to trigger`
                            : null,
                        `placed ${o.placed_at}`,
                        o.notes || null,
                        o.advice_call_id != null ? `🎯 answers call #${o.advice_call_id}` : null,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>
                  </td>
                  <td className="num hide-sm">{o.last_price != null ? fmtNum(o.last_price) : "—"}</td>
                  <td className="num hide-sm" title="Where the trigger sits vs the last price">
                    {o.order_type === "market" ? (
                      <span className="muted">at open</span>
                    ) : o.distance_pct != null ? (
                      fmtPct1(o.distance_pct)
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="hide-sm">{o.placed_at}</td>
                  <td className="hide-sm muted" style={{ fontSize: 12 }}>
                    {o.notes}
                    {o.advice_call_id != null && (
                      <span title="Placed from the advisor's call — the scorecard reads it as acting on that call">
                        {" "}
                        · 🎯 answers call #{o.advice_call_id}
                      </span>
                    )}
                  </td>
                  <td style={{ whiteSpace: "nowrap" }}>
                    <button
                      type="button"
                      className="quiet-sm"
                      onClick={() => onFilled?.(o)}
                      aria-label={`Record the fill of ${o.ticker}`}
                      title="Record the fill — opens the transaction form prefilled; saving it marks this order filled and links it"
                    >
                      ✓
                    </button>{" "}
                    <button
                      type="button"
                      className="quiet-sm"
                      onClick={() => {
                        if (window.confirm(`Mark ${describe(o)} as cancelled at the broker?`))
                          void act(() => api.updateOrder(o.id, { status: "cancelled" }));
                      }}
                      title="Mark cancelled at the broker"
                    >
                      ✕
                    </button>{" "}
                    <button
                      type="button"
                      className="danger"
                      onClick={() => removeOrder(o)}
                      title="Delete the row entirely (for typos — keeps no history)"
                    >
                      🗑
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {resolved.length > 0 && (
        <details style={{ marginTop: 8 }}>
          <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
            Resolved ({resolved.length})
          </summary>
          {resolved.map((o) => (
            <div key={o.id} className="row-split" style={{ padding: "6px 0", borderTop: "1px solid var(--border)" }}>
              <div style={{ fontSize: 13 }}>
                {o.status === "filled" ? "✓" : "✕"} {describe(o)}{" "}
                <span className="muted" style={{ fontSize: 12 }}>
                  {o.status}
                  {o.resolved_at && ` · ${fmtDayStamp(o.resolved_at)}`}
                  {o.filled_transaction_id != null && " · linked to its transaction"}
                </span>
                {o.status === "filled" && o.filled_transaction_id == null && (
                  <div
                    style={{ color: "var(--amber)", fontSize: 12 }}
                    title="Marking an order filled records nothing by itself — add the transaction with the broker's fill price and it links up here"
                  >
                    ⚠ no transaction recorded yet — the position hasn't updated
                  </div>
                )}
              </div>
              <button
                type="button"
                className="danger"
                onClick={() => removeOrder(o)}
                title="Delete from history"
              >
                🗑
              </button>
            </div>
          ))}
        </details>
      )}
    </PhoneFold>
  );
}

function HoldingDetails({
  h,
  themes,
  onError,
  lastSplit,
  onSplit,
  dismissedSplits,
  onSplitRestored,
}: {
  h: Holding;
  themes: ThemesState;
  onError: (msg: string | null) => void;
  lastSplit: SplitResult | null;
  onSplit: (result: SplitResult) => void;
  /** Split offers of this ticker the owner dismissed (stage 9). */
  dismissedSplits: SplitOffers["dismissed"];
  onSplitRestored: () => void;
}) {
  const base = getBaseCurrency();
  return (
    <div style={{ padding: "8px 4px" }}>
      {h.name && (
        <div className="show-sm muted" style={{ fontSize: 12, marginBottom: 6 }}>
          {h.name}
        </div>
      )}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "auto 1fr",
          gap: "6px 14px",
          fontSize: 13,
        }}
      >
        <span className="show-sm muted">Qty</span>
        <span className="show-sm">{fmtNum(h.quantity, 4)}</span>
        <span className="show-sm muted">Avg cost</span>
        <span className="show-sm">{fmtMoney(h.avg_cost, h.currency)}</span>
        <span className="show-sm muted">Value</span>
        <span className="show-sm">{fmtMoney(h.market_value)}</span>
        {h.fx_pnl != null && Math.abs(h.fx_pnl) >= 0.005 && (
          <>
            <span className="show-sm muted">P&L split</span>
            <span className="show-sm">
              price {fmtMoney(h.price_pnl)} · FX {fmtMoney(h.fx_pnl)}
            </span>
          </>
        )}
        <span className="show-sm muted">Last close</span>
        <span className="show-sm">
          {fmtMoney(h.last_close, h.currency)}
          {extendedTag(extendedKind(h)) && (
            <span className="muted">
              {" "}· price is {extendedKind(h) === "pre" ? "pre-market" : "after-hours"}
            </span>
          )}
        </span>
        <span className="muted">Cost basis</span>
        <span>
          {fmtMoney(h.cost_basis, h.currency)}
          {h.currency !== base && h.cost_basis_base != null && (
            <span className="muted"> ≈ {fmtMoney(h.cost_basis_base)} at purchase-date FX</span>
          )}
        </span>
        <span className="show-sm muted">XIRR</span>
        <span
          className="show-sm"
          title={
            h.xirr_annualized
              ? "Money-weighted return, annualized"
              : "Money-weighted return since the position was opened (held under a year — not annualized)"
          }
        >
          <Pct value={h.xirr_pct} />
          {h.xirr_annualized && (
            <span className="muted" style={{ fontSize: 11 }}> p.a.</span>
          )}
        </span>
        <span className="show-sm muted">Weight</span>
        <span className="show-sm">{fmtPct1(h.weight_pct)}</span>
        <span className="muted">Sector</span>
        <span>{h.sector || "—"}</span>
        <span className="muted">Theme</span>
        <span>
          <ThemePicker
            ticker={h.ticker}
            themes={themes.themes}
            onChanged={themes.reload}
            onError={onError}
          />
        </span>
        {h.next_earnings && (
          <>
            <span className="muted">Earnings</span>
            <span title="Next scheduled report date (Alpha Vantage calendar)">
              📅 {new Date(h.next_earnings + "T00:00:00").toLocaleDateString()}
            </span>
          </>
        )}
      </div>
      <SplitForm ticker={h.ticker} result={lastSplit} onApplied={onSplit} />
      {dismissedSplits.map((d) => (
        <div key={`${d.date}-${d.ratio}`} className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          Dismissed split offer: {splitOfferLine(d)} ·{" "}
          <button
            type="button"
            className="ghost"
            onClick={async () => {
              onError(null);
              try {
                await api.restoreSplitOffer(d);
                onSplitRestored();
              } catch (err) {
                onError((err as Error).message);
              }
            }}
          >
            Restore
          </button>
        </div>
      ))}
    </div>
  );
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** The ▸ panel's "Apply split" row. Rescales every per-share record of the
 * ticker (transactions, open orders, alerts, watchlist targets, scorecard
 * calls) and resets its stored price history — not undoable, hence the
 * confirm naming the ticker and ratio. `result` is the page's: a successful
 * apply reloads the holdings table, which remounts this form (clearing the
 * inputs, as wanted). */
function SplitForm({
  ticker,
  result,
  onApplied,
}: {
  ticker: string;
  result: SplitResult | null;
  onApplied: (result: SplitResult) => void;
}) {
  const today = todayLocalISO();
  const [ratio, setRatio] = useState("");
  const [date, setDate] = useState(today);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const r = Number(ratio);
    // The API's own rule (422 otherwise), checked first so the confirm
    // never names a nonsense split.
    if (!(r > 0) || r === 1) {
      setError("Ratio must be above 0 and not 1 — 2 for a 2-for-1, 0.5 for a 1-for-2.");
      return;
    }
    if (
      !window.confirm(
        `Apply a ${fmtSplit(r)} to ${ticker}, effective ${date}? Every transaction, ` +
          `order, alert, watchlist level and scorecard call from before that day is rescaled ` +
          "and its price history reset. The inverse ratio on the same date undoes it."
      )
    )
      return;
    setError(null);
    setApplying(true);
    try {
      onApplied(await api.applySplit(ticker, r, date));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setApplying(false);
    }
  }

  return (
    <>
      <form onSubmit={submit} className="form-row" style={{ marginTop: 12 }}>
        <Field label="Apply split">
          <input
            required
            type="number"
            step="any"
            min="0"
            placeholder="2 = 2-for-1, 0.5 = 1-for-2"
            title="Shares after ÷ shares before"
            value={ratio}
            onChange={(e) => setRatio(e.target.value)}
            style={{ width: 180 }}
          />
        </Field>
        <Field label="Effective date">
          <input
            type="date"
            required
            value={date}
            max={today}
            onChange={(e) => setDate(e.target.value)}
          />
        </Field>
        <button
          type="submit"
          disabled={applying}
          title={`Rescale every per-share record of ${ticker} and reset its price history`}
        >
          {applying ? "Applying…" : "Apply"}
        </button>
      </form>
      {error && <ErrorNote message={error} />}
      {result && (
        <div style={{ marginTop: 8, fontSize: 12, color: "var(--green)" }}>
          ✓ {fmtSplit(result.ratio)} applied · {plural(result.transactions_adjusted, "transaction")},{" "}
          {plural(result.orders_adjusted, "order")}, {plural(result.alerts_adjusted, "alert")},{" "}
          {plural(result.watchlist_adjusted, "watchlist target")},{" "}
          {plural(result.calls_adjusted, "call")} adjusted · price history reset
        </div>
      )}
    </>
  );
}

export function TransactionForm({
  initial,
  draft,
  onSaved,
  onCancel,
}: {
  initial?: Transaction | null;
  /** Prefill for a NEW transaction (no id — still creates): the ✓-filled
   * order handing over its ticker/side/quantity. Price stays empty on
   * purpose — the real fill comes from the broker confirmation. */
  draft?: (Partial<Transaction> & { orderId?: number }) | null;
  onSaved: () => void;
  onCancel?: () => void;
}) {
  const today = todayLocalISO();
  const seed = initial ?? draft;
  const [ticker, setTicker] = useState(seed?.ticker ?? "");
  const [type, setType] = useState<TxType>(seed?.type ?? "BUY");
  const [date, setDate] = useState(initial?.date ?? today);
  const [quantity, setQuantity] = useState(seed?.quantity != null ? String(seed.quantity) : "");
  const [price, setPrice] = useState(initial ? String(initial.price) : "");
  const [fees, setFees] = useState(initial && initial.fees ? String(initial.fees) : "");
  const [notes, setNotes] = useState(seed?.notes ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [quoteHint, setQuoteHint] = useState<string | null>(null);
  // The API refused a SELL larger than the position held that day: offer the
  // explicit "record it anyway" tick (earlier buys missing from the log).
  const [oversellRefused, setOversellRefused] = useState(false);
  const [allowOversell, setAllowOversell] = useState(false);
  // Changing what the sale is invalidates the earlier answer and the tick.
  useEffect(() => {
    setOversellRefused(false);
    setAllowOversell(false);
  }, [ticker, type, date, quantity]);
  // Don't overwrite a price the user typed (or an existing transaction's price).
  const priceTouched = useRef(!!initial);
  // In a ✓-fill draft the price must STAY empty — the execution price comes
  // from the broker confirmation, and a plausible live quote silently
  // prefilled here is exactly the wrong-cost-basis trap the empty field
  // exists to prevent. The quote still shows as a hint, never as a value.
  const isDraftFill = !!draft && !initial;

  const isDividend = type === "DIVIDEND";

  // Prefill the price with the current market price once a ticker is entered.
  useEffect(() => {
    const t = ticker.trim().toUpperCase();
    // A price nobody typed was quoted for the ticker and type before this
    // change: a share price left under "Total amount", or under another
    // name, would be saved as if it were meant (2026-12-22 review).
    if (!priceTouched.current) setPrice("");
    setQuoteHint(null);
    if (!t || isDividend) return;
    // A slow answer for what was in the field before is dropped.
    let stale = false;
    const timer = setTimeout(async () => {
      try {
        const q = await api.quote(t);
        if (stale || q.price == null) return;
        setQuoteHint(`${q.price} ${q.currency}`);
        // Only prefill an empty or untouched field, and via the functional
        // updater so we read the current price (not a stale closure) — never
        // clobber an execution price the user typed.
        if (!isDraftFill) {
          setPrice((p) => (!priceTouched.current || p === "" ? String(q.price) : p));
        }
      } catch {
        // No quote, no hint: the price is typed by hand.
      }
    }, 600);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticker, isDividend]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    // A date decades back is nearly always a typo (2005 for 2025).
    if (
      isVeryOldDate(date, today) &&
      !window.confirm(`The date ${date} is more than 20 years ago. Save it anyway?`)
    ) {
      return;
    }
    setSaving(true);
    try {
      const payload = {
        ticker: ticker.trim().toUpperCase(),
        type,
        date,
        quantity: isDividend ? 0 : Number(quantity),
        // Fees are hidden for a dividend; don't submit a stale value left over
        // from a prior BUY/SELL selection.
        price: Number(price),
        fees: isDividend ? 0 : fees ? Number(fees) : 0,
        notes,
        // A fill draft names the order it executes — the backend links
        // exactly that one instead of guessing from ticker+side.
        ...(!initial && draft ? { order_id: draft.orderId } : {}),
        ...(type === "SELL" && allowOversell ? { allow_oversell: true } : {}),
      };
      if (initial) {
        await api.updateTransaction(initial.id, payload);
      } else {
        await api.createTransaction(payload);
        setTicker("");
        setQuantity("");
        setPrice("");
        setFees("");
        setNotes("");
        priceTouched.current = false;
      }
      onSaved();
    } catch (err) {
      const message = (err as Error).message;
      setError(message);
      if (isOversellError(message)) setOversellRefused(true);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <div className="form-row">
        <Field label="Ticker">
          <TickerInput
            required
            placeholder="e.g. AAPL, VUSA.L, BTC-USD"
            value={ticker}
            onChange={setTicker}
            width={160}
          />
        </Field>
        <Field label="Type">
          <select value={type} onChange={(e) => setType(e.target.value as TxType)}>
            <option value="BUY">Buy</option>
            <option value="SELL">Sell</option>
            <option value="DIVIDEND">Dividend</option>
            <option value="RSU">RSU (stock grant)</option>
          </select>
        </Field>
        <Field label="Date">
          <input type="date" required value={date} max={today} onChange={(e) => setDate(e.target.value)} />
        </Field>
        {!isDividend && (
          <Field label="Quantity">
            <input
              required
              type="number"
              step="any"
              min="0"
              placeholder="Shares"
              value={quantity}
              onChange={(e) => setQuantity(e.target.value)}
              style={{ width: 110 }}
            />
          </Field>
        )}
        <Field label={<>{isDividend
              ? "Total amount"
              : type === "RSU"
                ? "Vest price per share"
                : "Price per share"}
            {quoteHint && <span style={{ textTransform: "none" }}> · now {quoteHint}</span>}</>}>
          <input
            required
            type="number"
            step="any"
            min="0"
            placeholder={
              isDividend
                ? "Cash received"
                : type === "RSU"
                  ? "Market price at vest"
                  : "Execution price"
            }
            value={price}
            onChange={(e) => {
              setPrice(e.target.value);
              // An emptied field is the quote's to fill again.
              priceTouched.current = e.target.value !== "";
            }}
            style={{ width: 130 }}
          />
        </Field>
        {!isDividend && (
          <Field label="Fees">
            <input
              type="number"
              step="any"
              min="0"
              placeholder="0"
              value={fees}
              onChange={(e) => setFees(e.target.value)}
              style={{ width: 90 }}
            />
          </Field>
        )}
        <Field label="Notes" style={{ flex: 1, minWidth: 140 }}>
          <input placeholder="Optional" value={notes} onChange={(e) => setNotes(e.target.value)} />
        </Field>
        <button type="submit" disabled={saving}>
          {saving ? "Saving…" : initial ? "Save changes" : "Add"}
        </button>
        {onCancel && (
          <button type="button" className="ghost" onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
      {error && <ErrorNote message={error} />}
      {oversellRefused && (
        <label style={{ display: "block", marginTop: 8 }}>
          <input
            type="checkbox"
            checked={allowOversell}
            onChange={(e) => setAllowOversell(e.target.checked)}
          />{" "}
          Record it anyway (earlier buys are missing from the log)
        </label>
      )}
    </form>
  );
}

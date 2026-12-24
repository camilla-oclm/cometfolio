import {
  Children,
  CSSProperties,
  ReactElement,
  ReactNode,
  cloneElement,
  isValidElement,
  useId,
} from "react";
import { fmtAsOf, fmtMoney, fmtPct, toneColor } from "../format";
import { Sort } from "../hooks/useSort";
import Icon from "./Icons";

export function Spinner({ label = "Loading…" }: { label?: string }) {
  return <div className="spinner">{label}</div>;
}

export function ErrorNote({ message }: { message: string }) {
  return <div className="error-note">{message}</div>;
}

export function EmptyState({ title, children }: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <div style={{ fontWeight: 600, color: "var(--text)" }}>{title}</div>
      <div>{children}</div>
    </div>
  );
}

export function Pct({ value }: { value: number | null | undefined }) {
  return <span style={{ color: toneColor(value) }}>{fmtPct(value)}</span>;
}

/** A quote row's fields that say what kind of print its price is. */
export interface PrintKindRow {
  extended?: string | null;
  session?: string | null;
}

/** Which extended-hours print a row's price is ("pre" | "post"), or
 * undefined for a regular-session one. Keys on `extended`, which outlives
 * the session: on a Saturday the price is still Friday's after-hours print
 * and `session` has moved on to "closed" — keying on the session hid the
 * badge all weekend. A backend that predates the field (undefined, not
 * null — null means "regular print or equal to the close") falls back to
 * the session, i.e. the old live-hours-only behaviour. */
export function extendedKind(row: PrintKindRow): "pre" | "post" | undefined {
  const kind = row.extended !== undefined ? row.extended : row.session;
  return kind === "pre" || kind === "post" ? kind : undefined;
}

/** Short badge text for a print kind from extendedKind; undefined for a
 * regular-session price. */
export function extendedTag(kind: string | null | undefined): string | undefined {
  return kind === "pre" ? "pre" : kind === "post" ? "AH" : undefined;
}

/** Whether any row's price is an extended-hours print — the Pre/AH column
 * shows only then. Outside US extended hours (and for EU-only tables) it
 * was a column of dashes that, at laptop width, pushed P&L behind a
 * horizontal scroll. Same resolver as the cells, so the column and its
 * badges always agree (Friday's after-hours print keeps it on Saturday). */
export function hasExtendedPrints(rows: PrintKindRow[]): boolean {
  return rows.some((r) => extendedKind(r) !== undefined);
}

/** The Pre/AH table cell: a badge + the extended print's move vs the last
 * completed close. "—" for a regular-session price (the Price and Day
 * columns already tell that story). */
export function ExtendedHours({
  kind,
  price,
  close,
}: {
  kind: string | null | undefined;
  price: number | null;
  close: number | null;
}) {
  const tag = extendedTag(kind);
  if (!tag) return <span className="muted">—</span>;
  const pct = price != null && close ? (price / close - 1) * 100 : null;
  return (
    <span
      title={
        kind === "pre"
          ? "Pre-market print — move vs the last close"
          : "After-hours print — move vs the last close"
      }
      style={{ whiteSpace: "nowrap" }}
    >
      <span className="ccy-tag" style={{ marginLeft: 0, marginRight: 5 }}>{tag}</span>
      <Pct value={pct} />
    </span>
  );
}

/** Clickable table header bound to a useSort instance. `num` right-aligns
 * the column and makes the first click sort descending (biggest first).
 * `className` passes through, e.g. "hide-sm" to drop the column on phones. */
export function SortTh<T>({ label, k, sort, num, className, title }: {
  /** Tooltip; the default says the header sorts. */
  title?: string;
  /** Node, not just string — so labels can carry hide-sm/show-sm spans
   * for a shorter phone-width header. */
  label: ReactNode;
  k: string;
  sort: Sort<T>;
  num?: boolean;
  className?: string;
}) {
  const active = sort.key === k;
  return (
    <th
      className={"sortable" + (num ? " num" : "") + (className ? ` ${className}` : "")}
      title={title ?? "Sort by this column"}
      onClick={() => sort.toggle(k, num)}
    >
      {label}
      {active && <span className="sort-arrow">{sort.dir === "asc" ? "▲" : "▼"}</span>}
    </th>
  );
}

export function StatCard({ label, value, sub, subColor, valueColor, title, className }: {
  /** Extra class on the card (e.g. `one-line`: the value never wraps). */
  className?: string;
  label: string;
  value: string;
  sub?: string;
  subColor?: string;
  /** Tone the headline number (the accountability tiles read red when
   * inaction cost money, green when acting paid). */
  valueColor?: string;
  title?: string;
}) {
  return (
    <div className={"panel stat-card" + (className ? ` ${className}` : "")} title={title}>
      <div className="label">{label}</div>
      <div className="value" style={valueColor ? { color: valueColor } : undefined}>
        {value}
      </div>
      {sub && (
        <div className="sub" style={{ color: subColor ?? "var(--muted)" }}>
          {sub}
        </div>
      )}
    </div>
  );
}

export function ToneBadge({ tone, children }: { tone: string; children: ReactNode }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

/** A summary line that opens into its detail on tap (2026-09-09 review
 * F8): the Conduct checks, the sweep's ticker chips, the quiet rows of a
 * table. Native <details>; `defaultOpen` for the rare case that should
 * start open. */
export function Fold({
  summary,
  children,
  defaultOpen = false,
  className,
}: {
  summary: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
  className?: string;
}) {
  return (
    <details className={"fold" + (className ? ` ${className}` : "")} open={defaultOpen || undefined}>
      <summary>{summary}</summary>
      <div className="fold-body">{children}</div>
    </details>
  );
}

/** A panel's explanation behind a one-line info toggle (2026-09-09 mobile
 * review F1 / decision D5): the paragraph that used to sit under every
 * panel header on every visit — on a phone it was the page. Native
 * <details>, closed by default everywhere; the long form lives in
 * docs/reference.html. */
export function Hint({
  children,
  label = "how it works",
  className,
}: {
  children: ReactNode;
  label?: string;
  className?: string;
}) {
  return (
    <details className={"hint" + (className ? ` ${className}` : "")}>
      <summary title="Show the explanation" aria-label={label}>
        <Icon name="info" inline />
        <span className="hint-label"> {label}</span>
      </summary>
      <div className="hint-body">{children}</div>
    </details>
  );
}

const CONTROL_TAGS = new Set(["input", "select", "textarea"]);

/** The shared form field (2026-11-14 review C4): a small label over a
 * control, with the label tied to the control. Tapping the label focuses the
 * control and a screen reader reads a name. A lone checkbox becomes a switch:
 * one tappable row, the box and its words together. With several controls
 * (or a component the label cannot reach) the wrapper is a labelled group. */
export function Field({
  label,
  children,
  className,
  style,
}: {
  label: ReactNode;
  children?: ReactNode;
  className?: string;
  style?: CSSProperties;
}) {
  const id = useId();
  const kids = Children.toArray(children);
  const cls = "field" + (className ? ` ${className}` : "");
  const control = kids.find(
    (k): k is ReactElement<{ id?: string; type?: string }> =>
      isValidElement(k) && typeof k.type === "string" && CONTROL_TAGS.has(k.type),
  );
  if (control && control.type === "input" && control.props.type === "checkbox" && kids.length === 1) {
    return (
      <div className={cls + " switch-field"} style={style}>
        <label className="switch-row">
          {control}
          <span>{label}</span>
        </label>
      </div>
    );
  }
  if (control) {
    const controlId = control.props.id ?? id;
    return (
      <div className={cls} style={style}>
        <label htmlFor={controlId}>{label}</label>
        {kids.map((k) =>
          k === control && control.props.id == null ? cloneElement(control, { id: controlId }) : k,
        )}
      </div>
    );
  }
  if (kids.length === 0) {
    return (
      <div className={cls} style={style}>
        <label>{label}</label>
      </div>
    );
  }
  return (
    <div className={cls} style={style} role="group" aria-labelledby={id}>
      <label id={id}>{label}</label>
      {children}
    </div>
  );
}

/** A page's heading on one line: its name, what the figures rest on (`sub`,
 * short) and when they were read, and its main action at the right. */
export function PageHead({
  title,
  sub,
  at,
  children,
}: {
  title: string;
  sub?: ReactNode;
  at?: number | null;
  children?: ReactNode;
}) {
  return (
    <div className="page-head">
      <h1 className="page-title">{title}</h1>
      <p className="page-sub">
        {/* An element of its own: the time's leading dot goes only when it stands first. */}
        {sub && <span>{sub}</span>}
        <AsOf at={at} />
      </p>
      {children && <div className="page-head-actions">{children}</div>}
    </div>
  );
}

/** A small "as of 14:05" after a page's subtitle: when its data was fetched
 * (the page reloads quietly when it comes back to the front, 2026-11-14 C2). */
export function AsOf({ at }: { at: number | null | undefined }) {
  const text = fmtAsOf(at);
  if (!text) return null;
  return (
    <span className="as-of" title="When this page's data was last fetched">
      <span className="as-of-dot">{" · "}</span>
      {text}
    </span>
  );
}

/** A table's price cell with the extras folded in (2026-11-14 review C1): the
 * price, then small lines under it. `day` adds the day's move (Watchlist,
 * where Price and Day were two columns); `showClose` adds the last close and,
 * while the price is an extended-hours print, its move against that close
 * (Holdings and Watchlist, where Close and Pre/AH were two more columns).
 * The extra lines are for wide screens; a phone keeps the price and a badge. */
export function PriceCell({
  price,
  currency,
  close,
  kind,
  day,
  showClose,
}: {
  price: number | null;
  currency?: string;
  close?: number | null;
  kind?: string | null;
  day?: number | null;
  showClose?: boolean;
}) {
  const tag = extendedTag(kind);
  return (
    <>
      <div className="price-main">
        {fmtMoney(price, currency)}
        {/* Phones drop the lines under; the badge still says what kind of print it is. */}
        {tag && (
          <span
            className="ccy-tag show-sm-inline"
            title={kind === "pre" ? "Pre-market print" : "After-hours print"}
          >
            {tag}
          </span>
        )}
      </div>
      {day !== undefined && (
        <div className="price-sub">
          <Pct value={day} />
        </div>
      )}
      {showClose && (
        <div className="price-sub hide-sm muted" title="The last completed close">
          close {fmtMoney(close ?? null, currency)}
        </div>
      )}
      {showClose && tag && (
        <div className="price-sub hide-sm">
          <ExtendedHours kind={kind} price={price} close={close ?? null} />
        </div>
      )}
    </>
  );
}

import { useRef, useState } from "react";

import { api, TaxMethod, TaxQuery, TaxReport } from "../api/client";
import { TaxBody, TaxNotice } from "../components/TaxTables";
import { AsOf, EmptyState, ErrorNote, Field, Hint, Spinner } from "../components/ui";
import { useFetch } from "../hooks/useFetch";
import { csvHref, METHOD_HINT, METHOD_LABEL, picksDiffer } from "../tax";

/** The pickers: year, method, currency, the CSV and "save as default". */
export function TaxPicks({
  report,
  picked = {},
  onPick,
  onSave,
  saving,
  saveError,
}: {
  report: TaxReport;
  /** What was just picked, shown while its report loads. */
  picked?: TaxQuery;
  onPick: (q: TaxQuery) => void;
  onSave: () => void;
  saving: boolean;
  saveError: string | null;
}) {
  const current = {
    year: picked.year ?? report.year,
    method: picked.method ?? report.method,
    currency: picked.currency ?? report.currency,
  };
  // The year on screen is always offered, even with nothing in it.
  const years = report.years.includes(current.year)
    ? report.years
    : [...report.years, current.year].sort((a, b) => b - a);
  return (
    <div className="panel tax-picks-panel">
      <div className="tax-picks">
        <Field label="Year" className="tax-pick-year">
          <select
            value={current.year}
            onChange={(e) => onPick({ ...current, year: Number(e.target.value) })}
          >
            {years.map((y) => (
              <option key={y} value={y}>
                {y}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Method" className="tax-pick-method">
          <select
            value={current.method}
            onChange={(e) => onPick({ ...current, method: e.target.value as TaxMethod })}
          >
            {report.methods.map((m) => (
              <option key={m} value={m}>
                {METHOD_LABEL[m]}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Currency" className="tax-pick-currency">
          <select
            value={current.currency}
            onChange={(e) => onPick({ ...current, currency: e.target.value })}
          >
            {report.currencies.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </Field>
        <div className="tax-actions">
          <a className="tax-csv" href={csvHref(report)} download>
            Download CSV
          </a>
          {picksDiffer(report) && (
            <button type="button" className="ghost" disabled={saving} onClick={onSave}>
              {saving ? "Saving…" : "Save as default"}
            </button>
          )}
        </div>
      </div>
      <Hint label="the two methods">
        <p>
          <strong>{METHOD_LABEL.average}.</strong> {METHOD_HINT.average}
        </p>
        <p>
          <strong>{METHOD_LABEL.fifo}.</strong> {METHOD_HINT.fifo} Many tax offices ask for this
          one. Holdings, the Dashboard and the Transactions list stay on average cost
          whatever you pick here.
        </p>
        <p>
          The page opens on your saved method and currency (Save as default keeps what you picked). The
          CSV holds every table on this page, one section each.
        </p>
      </Hint>
      {saveError && <ErrorNote message={saveError} />}
    </div>
  );
}

/** Stage 12 (E2): a yearly summary to fill in a tax return from, checked
 * against the broker's statement. */
export default function Tax() {
  const [pick, setPick] = useState<TaxQuery>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const tax = useFetch(() => api.tax(pick), [pick.year, pick.method, pick.currency]);
  // A new pick clears the fetch's data: the last report stays on screen,
  // dimmed, until the new one is in, so the pickers never vanish.
  const last = useRef<TaxReport | null>(null);
  if (tax.data) last.current = tax.data;

  async function save(report: TaxReport) {
    setSaving(true);
    setSaveError(null);
    try {
      await api.updateSettings({ tax_method: report.method, tax_currency: report.currency });
      tax.reload();
    } catch (e) {
      setSaveError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  // After a failed pick the last report (and its pickers) stay, under the error.
  const report = tax.data ?? last.current;
  return (
    <>
      <h1 className="page-title">Tax</h1>
      <p className="page-sub">
        One year of sales, dividends, interest and fees
        {tax.data ? ` in ${tax.data.currency}, on ${METHOD_LABEL[tax.data.method].toLowerCase()}` : ""}.
        <AsOf at={tax.updatedAt} />
      </p>
      <TaxNotice />
      {tax.error && <ErrorNote message={tax.error} />}
      {tax.loading && !report ? (
        <Spinner label="Adding up the year…" />
      ) : report ? (
        <>
          <TaxPicks
            report={report}
            picked={pick}
            onPick={setPick}
            onSave={() => save(report)}
            saving={saving}
            saveError={saveError}
          />
          {report.years.length === 0 ? (
            <div className="panel mt">
              <EmptyState icon="🧾" title="Nothing to sum up yet">
                Sales, dividends, interest and rewards show up here by calendar year as you record them.
              </EmptyState>
            </div>
          ) : (
            <div className={tax.loading ? "tax-body loading" : "tax-body"}>
              <TaxBody report={report} />
            </div>
          )}
        </>
      ) : null}
    </>
  );
}

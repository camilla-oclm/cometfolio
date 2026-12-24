import { ChangeEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, ImportPreview, ImportResult } from "../api/client";
import { Field, ErrorNote } from "./ui";
import PhoneFold from "./PhoneFold";

/** The largest file the server takes (its limit on a request is a little above). */
const MAX_FILE_BYTES = 2_000_000;

/** Broker statement import as a row of Settings. `target` is a visit that
 * came for it (/settings#import): open on a phone, and in view. */
export default function ImportCsv({ target = false }: { target?: boolean }) {
  const boxRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (target) boxRef.current?.scrollIntoView?.({ block: "start" });
  }, [target]);
  return (
    <div id="import" ref={boxRef}>
      <PhoneFold keep={target ? "settings.import.visit" : "settings.import"} title="Import broker statement" note="CSV" open={target}>
        <CsvImport />
      </PhoneFold>
    </div>
  );
}

/** The import itself (Settings and the welcome page): pick a CSV, review what
 * was parsed (with ticker remapping for non-Yahoo symbols), then commit. */
export function CsvImport({ onImported }: { onImported?: (r: ImportResult) => void }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [content, setContent] = useState<string | null>(null);
  const [fileName, setFileName] = useState("");
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [result, setResult] = useState<ImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setError(null);
    setResult(null);
    setPreview(null);
    if (file.size > MAX_FILE_BYTES) {
      setError(`${file.name} is over 2 MB. Split it into smaller files; the same row is never imported twice.`);
      e.target.value = "";
      return;
    }
    setBusy(true);
    try {
      const text = await file.text();
      const p = await api.importPreview(text);
      setContent(text);
      setFileName(file.name);
      setPreview(p);
      setMapping({ ...p.suggested_mapping });
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  async function commit() {
    if (!content) return;
    setError(null);
    setBusy(true);
    try {
      const r = await api.importCommit(content, mapping);
      setResult(r);
      setPreview(null);
      setContent(null);
      onImported?.(r);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="row-split">
        <div className="muted" style={{ fontSize: 12, flex: "1 1 260px" }}>
          Supports Revolut trading statements and generic CSVs
          (date, ticker, type, quantity, price, fees). Cash rows come in as deposits
          and withdrawals (they feed the Goal page);
          re-importing the same statement won't create duplicates.
        </div>
        <button className="ghost" onClick={() => fileRef.current?.click()} disabled={busy}>
          {busy ? "Working…" : "Choose CSV…"}
        </button>
        <input
          ref={fileRef}
          type="file"
          aria-label="Choose a CSV file"
          accept=".csv,text/csv"
          style={{ display: "none" }}
          onChange={onFile}
        />
      </div>

      {error && <ErrorNote message={error} />}

      {preview && (
        <div className="mt">
          <strong>{fileName}</strong> — found{" "}
          {Object.entries(preview.counts)
            .map(([k, v]) => `${v} ${k}`)
            .join(", ") || "no transactions"}
          {preview.cash_flow_count > 0 && (
            <span className="muted">
              {" "}· {preview.cash_flow_count} deposits/withdrawals (feed the Goal page)
            </span>
          )}
          {preview.warnings.map((w, i) => (
            <div key={i} className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              {w}
            </div>
          ))}

          {Object.keys(mapping).length > 0 && (
            <div className="mt">
              <div style={{ fontWeight: 600, marginBottom: 6 }}>
                Confirm ticker symbols for Yahoo Finance
              </div>
              <div className="form-row">
                {Object.keys(mapping).map((orig) => (
                  <Field key={orig} label={`${orig} →`}>
                    <input
                      value={mapping[orig]}
                      onChange={(e) =>
                        setMapping((m) => ({ ...m, [orig]: e.target.value }))
                      }
                      style={{ width: 120 }}
                    />
                  </Field>
                ))}
              </div>
            </div>
          )}

          <div className="mt table-wrap" style={{ maxHeight: 240, overflowY: "auto" }}>
            <table>
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Ticker</th>
                  <th>Type</th>
                  <th className="num">Qty</th>
                  <th className="num">Price / Amount</th>
                  <th className="num">Fees</th>
                  <th>Ccy</th>
                </tr>
              </thead>
              <tbody>
                {preview.transactions.map((t, i) => (
                  <tr key={i}>
                    <td>{t.date}</td>
                    <td className="ticker-cell">{mapping[t.ticker] || t.ticker}</td>
                    <td>{t.type}</td>
                    <td className="num">{t.type === "DIVIDEND" ? "—" : t.quantity}</td>
                    <td className="num">{t.price}</td>
                    <td className="num">{t.fees || ""}</td>
                    <td className="muted">{t.currency}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="mt">
            <button onClick={commit} disabled={busy || preview.transactions.length === 0}>
              {busy ? "Importing…" : `Import ${preview.transactions.length} transactions`}
            </button>{" "}
            <button
              className="ghost"
              onClick={() => {
                setPreview(null);
                setContent(null);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {result && (
        <div className="mt" style={{ color: "var(--green)" }}>
          ✓ Imported {result.imported} transactions
          {result.imported_cash_flows > 0 && ` and ${result.imported_cash_flows} cash flows`}
          {result.skipped_duplicates + result.skipped_duplicate_flows > 0 && (
            <span className="muted">
              {" "}(skipped {result.skipped_duplicates + result.skipped_duplicate_flows}{" "}
              duplicates)
            </span>
          )}{" "}
          <Link to="/portfolio">See them in Portfolio →</Link>
        </div>
      )}
    </>
  );
}

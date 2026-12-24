import { FormEvent, useState } from "react";
import { api, GoalReport, OtherAssetKind, OtherAssetRow } from "../api/client";
import Icon from "./Icons";
import { deleteWithUndo, useVisible } from "../hooks/useDeletes";
import { fmtMoney, todayLocalISO } from "../format";
import { KIND_ORDER, kindName, signedAmount, wealthParts } from "../goalAssets";
import { ErrorNote, Field, Fold, Hint } from "./ui";

const CURRENCIES = ["EUR", "USD", "GBP", "CHF"];

function fmtDay(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

function CurrencyField({ value, onChange, base, listId }: { value: string; onChange: (v: string) => void; base: string; listId: string }) {
  return (
    <Field label="Currency">
      <input
        required
        maxLength={3}
        list={listId}
        value={value}
        onChange={(e) => onChange(e.target.value.toUpperCase())}
        style={{ width: 70 }}
      />
      <datalist id={listId}>
        {[base, ...CURRENCIES]
          .filter((c, i, all) => all.indexOf(c) === i)
          .map((c) => (
            <option key={c} value={c} />
          ))}
      </datalist>
    </Field>
  );
}

function KindField({ value, onChange }: { value: OtherAssetKind; onChange: (k: OtherAssetKind) => void }) {
  return (
    <Field label="Kind">
      <select value={value} onChange={(e) => onChange(e.target.value as OtherAssetKind)}>
        {KIND_ORDER.map((k) => (
          <option key={k} value={k}>
            {kindName(k)}
          </option>
        ))}
      </select>
    </Field>
  );
}

/** Adds an asset or a debt with its first value. */
function AddAssetForm({ base, onSaved }: { base: string; onSaved: () => void }) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<OtherAssetKind>("savings");
  const [currency, setCurrency] = useState(base);
  const [value, setValue] = useState("");
  const [date, setDate] = useState(todayLocalISO());
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    setError(null);
    setSaving(true);
    try {
      await api.addOtherAsset({ name: name.trim(), kind, currency, value: Number(value), date });
      setName("");
      setValue("");
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <div className="form-row">
        <Field label="Name">
          <input required maxLength={80} placeholder="e.g. Savings account" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <KindField value={kind} onChange={setKind} />
        <CurrencyField value={currency} onChange={setCurrency} base={base} listId="asset-ccy-add" />
        <Field label={kind === "debt" ? "Amount owed" : "Worth"}>
          <input
            required
            type="number"
            step="any"
            min="0"
            inputMode="decimal"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            style={{ width: 130 }}
          />
        </Field>
        <Field label="On">
          <input required type="date" max={todayLocalISO()} value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <button type="submit" disabled={saving}>
          {saving ? "Saving…" : "Add"}
        </button>
      </div>
      {error && <ErrorNote message={error} />}
    </form>
  );
}

/** A new value for an asset: what it is worth on a day. */
function AddValueForm({ row, onSaved, onCancel }: { row: OtherAssetRow; onSaved: () => void; onCancel: () => void }) {
  const [value, setValue] = useState("");
  const [date, setDate] = useState(todayLocalISO());
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    setError(null);
    setSaving(true);
    try {
      await api.addOtherAssetValue(row.id, { value: Number(value), date });
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <div className="form-row">
        <Field label={row.kind === "debt" ? `Amount owed (${row.currency})` : `Worth (${row.currency})`}>
          <input
            required
            autoFocus
            type="number"
            step="any"
            min="0"
            inputMode="decimal"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            style={{ width: 140 }}
          />
        </Field>
        <Field label="On">
          <input required type="date" max={todayLocalISO()} value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <button type="submit" disabled={saving}>
          {saving ? "Saving…" : "Save value"}
        </button>
        <button type="button" className="ghost" onClick={onCancel}>
          Cancel
        </button>
      </div>
      <div className="muted" style={{ fontSize: 12 }}>
        A value on a day already listed replaces it.
      </div>
      {error && <ErrorNote message={error} />}
    </form>
  );
}

function EditAssetForm({ row, base, onSaved, onCancel }: { row: OtherAssetRow; base: string; onSaved: () => void; onCancel: () => void }) {
  const [name, setName] = useState(row.name);
  const [kind, setKind] = useState<OtherAssetKind>(row.kind);
  const [currency, setCurrency] = useState(row.currency);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    setError(null);
    setSaving(true);
    try {
      await api.editOtherAsset(row.id, { name: name.trim(), kind, currency });
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <div className="form-row">
        <Field label="Name">
          <input required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <KindField value={kind} onChange={setKind} />
        <CurrencyField value={currency} onChange={setCurrency} base={base} listId={`asset-ccy-${row.id}`} />
        <button type="submit" disabled={saving}>
          {saving ? "Saving…" : "Save"}
        </button>
        <button type="button" className="ghost" onClick={onCancel}>
          Cancel
        </button>
      </div>
      {error && <ErrorNote message={error} />}
    </form>
  );
}

type Mode = { id: number; what: "value" | "edit" } | null;

/** Assets and debts outside the broker (stage 11, E4): a list with the latest
 * value and its date, add / edit / a new value / delete (undo toast), and the
 * total wealth in its parts. They count in the Goal only. */
export default function OutsideAssets({ g, onChanged }: { g: GoalReport; onChanged: () => void }) {
  const base = g.base_currency;
  const rows = useVisible("asset", g.outside.assets);
  const [mode, setMode] = useState<Mode>(null);
  const [error, setError] = useState<string | null>(null);
  const parts = wealthParts(g);
  const done = () => {
    setMode(null);
    onChanged();
  };

  return (
    <div className="panel mt">
      <h3>Assets & debts outside the broker</h3>
      <div className="panel-sub">
        Savings, a pension, a flat, a loan. They count in this page's total wealth and nowhere else.
      </div>
      <Hint label="what counts, and how">
        Each line has a name, a kind, a currency and dated values: what it was worth on a day. The latest value on or
        before a day is what counts that day, so the chart steps up or down on each new value. A debt is the amount you
        owe, typed as a positive number, and is subtracted. Foreign currencies are converted at today's rate (on the
        chart, at the rate of each day). Adding or changing a value is not a deposit and not a return: the plan's pace
        and the market part of the gap leave it out. The Dashboard, returns, risk, the share card and the adviser's
        report only see the broker.
      </Hint>

      <div className="kv-grid" style={{ marginTop: 10 }}>
        <div className="kv">
          <div className="k">Holdings</div>
          <div className="v">{fmtMoney(parts.holdings)}</div>
        </div>
        <div className="kv">
          <div className="k">Cash</div>
          <div className="v">{parts.cash == null ? "—" : fmtMoney(parts.cash)}</div>
        </div>
        <div className="kv">
          <div className="k">Outside the broker</div>
          <div className="v">{fmtMoney(parts.outside)}</div>
        </div>
        <div className="kv">
          <div className="k">Total wealth</div>
          <div className="v">
            <strong>{fmtMoney(g.total_wealth)}</strong>
          </div>
        </div>
      </div>

      {g.outside.unconverted.length > 0 && (
        <div className="warn-note" role="status" style={{ marginTop: 10 }}>
          Left out of the total, no exchange rate to {base} yet: {g.outside.unconverted.join(", ")}. They are not counted
          one for one.
        </div>
      )}
      {error && <ErrorNote message={error} />}

      {rows.length > 0 && (
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table className="cash-table asset-table">
            <thead>
              <tr>
                <th>Name</th>
                <th className="num">Latest value</th>
                <th className="hide-sm">As of</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <AssetLine
                  key={r.id}
                  row={r}
                  base={base}
                  mode={mode?.id === r.id ? mode.what : null}
                  setMode={(what) => setMode(what ? { id: r.id, what } : null)}
                  onChanged={done}
                  onError={setError}
                  reload={onChanged}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length === 0 && (
        <div className="muted" style={{ fontSize: 13, marginTop: 10 }}>
          Nothing outside the broker yet.
        </div>
      )}

      <Fold summary="Add an asset or a debt" className="small">
        <AddAssetForm base={base} onSaved={onChanged} />
      </Fold>
    </div>
  );
}

function AssetLine({
  row,
  base,
  mode,
  setMode,
  onChanged,
  onError,
  reload,
}: {
  row: OtherAssetRow;
  base: string;
  mode: "value" | "edit" | null;
  setMode: (what: "value" | "edit" | null) => void;
  onChanged: () => void;
  onError: (m: string | null) => void;
  reload: () => void;
}) {
  const values = useVisible("assetvalue", row.values);
  const fmt = (v: number) => fmtMoney(v, row.currency);
  const foreign = row.currency !== base;
  return (
    <>
      <tr>
        <td className="name-cell">
          {row.name}
          <div>
            <span className="ccy-tag">{kindName(row.kind)}</span>
          </div>
        </td>
        <td className="num">
          {row.latest ? signedAmount(row, row.latest.value, fmt) : "—"}
          {foreign && row.base_value != null && (
            <div className="muted" style={{ fontSize: 11 }}>
              {fmtMoney(row.base_value, base)}
            </div>
          )}
          {row.latest && row.base_value == null && (
            <div className="muted" style={{ fontSize: 11 }}>
              no rate to {base}
            </div>
          )}
          <div className="muted show-sm" style={{ fontSize: 11 }}>
            {row.latest ? fmtDay(row.latest.date) : ""}
          </div>
        </td>
        <td className="muted hide-sm">{row.latest ? fmtDay(row.latest.date) : "—"}</td>
        <td className="cash-actions">
          <div className="cash-actions-box">
            <button
              type="button"
              className="ghost"
              title="Add a new value"
              aria-label={`Add a new value for ${row.name}`}
              onClick={() => setMode(mode === "value" ? null : "value")}
            >
              +
            </button>
            <button
              type="button"
              className="ghost"
              title="Edit name, kind or currency"
              aria-label={`Edit ${row.name}`}
              onClick={() => setMode(mode === "edit" ? null : "edit")}
            >
              <Icon name="edit" inline />
            </button>
            <button
              type="button"
              className="danger"
              title="Delete this line and all its values"
              aria-label={`Delete ${row.name}`}
              onClick={() => {
                onError(null);
                deleteWithUndo({
                  kind: "asset",
                  id: row.id,
                  label: row.name,
                  path: `/api/goal/assets/${row.id}`,
                  onSent: reload,
                  onError,
                });
              }}
            >
              <Icon name="close" inline />
            </button>
          </div>
        </td>
      </tr>
      {mode === "value" && (
        <tr>
          <td colSpan={4}>
            <AddValueForm row={row} onSaved={onChanged} onCancel={() => setMode(null)} />
          </td>
        </tr>
      )}
      {mode === "edit" && (
        <tr>
          <td colSpan={4}>
            <EditAssetForm row={row} base={base} onSaved={onChanged} onCancel={() => setMode(null)} />
          </td>
        </tr>
      )}
      {values.length > 1 && (
        <tr>
          <td colSpan={4} style={{ paddingTop: 0 }}>
            <Fold summary={`${values.length} values`} className="small">
              <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
                {[...values].reverse().map((v) => (
                  <li key={v.id} className="row-split">
                    <span>
                      {fmtDay(v.date)} · {signedAmount(row, v.value, fmt)}
                    </span>
                    <button
                      type="button"
                      className="danger"
                      title="Delete this value"
                      aria-label={`Delete the value of ${fmtDay(v.date)}`}
                      onClick={() => {
                        onError(null);
                        deleteWithUndo({
                          kind: "assetvalue",
                          id: v.id,
                          label: `${row.name} value of ${fmtDay(v.date)}`,
                          path: `/api/goal/assets/${row.id}/values/${v.date}`,
                          onSent: reload,
                          onError,
                        });
                      }}
                    >
                      <Icon name="close" inline />
                    </button>
                  </li>
                ))}
              </ul>
            </Fold>
          </td>
        </tr>
      )}
    </>
  );
}

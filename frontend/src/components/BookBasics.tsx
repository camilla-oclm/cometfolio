import { Settings } from "../api/client";
import { BENCHMARKS } from "../benchmarks";
import useBaseCurrency from "../hooks/useBaseCurrency";
import { announceSettings } from "../settingsEvent";
import { CardStatus, useSave } from "./settingsParts";
import { Field } from "./ui";

const CURRENCY_NAMES: Record<string, string> = {
  USD: "US dollar",
  EUR: "Euro",
  GBP: "British pound",
  CHF: "Swiss franc",
  JPY: "Japanese yen",
  CAD: "Canadian dollar",
  AUD: "Australian dollar",
};

/** The base currency and the benchmark (Settings and the welcome page), saved
 * as they are picked. In a new book the currency changes at once: there is
 * nothing to convert, so nothing to ask. */
export function BookBasics({ settings, onSaved }: { settings: Settings; onSaved: (s: Settings) => void }) {
  const { save, saving, note, error } = useSave((s) => {
    announceSettings(s); // the sidebar shows the currency too
    onSaved(s);
  });
  const currency = useBaseCurrency(settings.base_currency);
  return (
    <>
      <div className="form-row">
        <Field label="Base currency">
          <select
            value={settings.base_currency}
            disabled={saving}
            onChange={(e) =>
              void (settings.welcome ? save({ base_currency: e.target.value }) : currency.ask(e.target.value))
            }
          >
            {settings.supported_currencies.map((c) => (
              <option key={c} value={c}>
                {CURRENCY_NAMES[c] ? `${c} · ${CURRENCY_NAMES[c]}` : c}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Benchmark">
          <select
            value={settings.benchmark}
            disabled={saving}
            onChange={(e) => void save({ benchmark: e.target.value })}
          >
            {Object.entries(BENCHMARKS).map(([symbol, name]) => (
              <option key={symbol} value={symbol}>
                {name}
              </option>
            ))}
            {!BENCHMARKS[settings.benchmark] && <option value={settings.benchmark}>{settings.benchmark}</option>}
          </select>
        </Field>
      </div>
      <CardStatus note={note} error={error} />
      {currency.dialog}
    </>
  );
}

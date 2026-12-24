import { useCallback, useMemo, useState } from "react";
import {
  ColumnDef,
  browserStorage,
  loadChoice,
  resetChoice,
  saveChoice,
  toggleColumn,
} from "../columnChoice";
import {
  PhoneTable,
  columnClass,
  loadPhoneColumns,
  resetPhoneColumns,
  savePhoneColumns,
  togglePhoneColumn,
} from "../phoneColumns";

/** Which columns a table shows, kept per browser (F4). `isShown(key)` is what
 * the table asks for each column. */
export function useColumnChoice(storageKey: string, cols: ColumnDef[]) {
  const [visible, setVisible] = useState(() => loadChoice(cols, storageKey, browserStorage()));

  const toggle = useCallback(
    (key: string) =>
      setVisible((v) => {
        const next = toggleColumn(cols, v, key);
        saveChoice(cols, storageKey, browserStorage(), next);
        return next;
      }),
    [cols, storageKey],
  );

  const reset = useCallback(() => {
    resetChoice(storageKey, browserStorage());
    setVisible(loadChoice(cols, storageKey, null));
  }, [cols, storageKey]);

  return useMemo(
    () => ({ visible, toggle, reset, isShown: (key: string) => visible.has(key) }),
    [visible, toggle, reset],
  );
}

/** The phone's own choice: which data columns show beside the ticker (kept per
 * browser, apart from the desktop choice). `isShown(key)` is for the cells. */
export function usePhoneColumns(table: PhoneTable) {
  const [chosen, setChosen] = useState(() => loadPhoneColumns(table, browserStorage()));

  const toggle = useCallback(
    (key: string) =>
      setChosen((c) => {
        const next = togglePhoneColumn(table, c, key);
        savePhoneColumns(table, browserStorage(), next);
        return next;
      }),
    [table],
  );

  const reset = useCallback(() => {
    resetPhoneColumns(table, browserStorage());
    setChosen(loadPhoneColumns(table, null));
  }, [table]);

  return useMemo(
    () => ({ table, chosen, toggle, reset, isShown: (key: string) => chosen.includes(key) }),
    [table, chosen, toggle, reset],
  );
}

/** What a table asks for each column: it is in the DOM when either choice shows
 * it, and `cls` hides it above 800 px (desktop choice) or below (phone choice). */
export function columnView(desktop: ReturnType<typeof useColumnChoice>, phone: ReturnType<typeof usePhoneColumns>) {
  return {
    show: (key: string) => desktop.isShown(key) || phone.isShown(key),
    cls: (key: string, extra = "") => columnClass(desktop.isShown(key), phone.isShown(key), extra),
  };
}

/** The "Columns" button with its list of checkboxes and a Reset. On a wide
 * screen it is the desktop choice; on a phone, which has room for only a few
 * columns, it is the phone's own short choice (`phone`). */
export default function ColumnChooser({
  cols,
  choice,
  phone,
}: {
  cols: ColumnDef[];
  choice: ReturnType<typeof useColumnChoice>;
  phone?: ReturnType<typeof usePhoneColumns>;
}) {
  return (
    <>
      {phone && <PhoneColumnChooser phone={phone} />}
      <DesktopColumnChooser cols={cols} choice={choice} />
    </>
  );
}

function PhoneColumnChooser({ phone }: { phone: ReturnType<typeof usePhoneColumns> }) {
  const full = phone.chosen.length >= phone.table.max;
  return (
    <details className="col-chooser show-sm">
      <summary>Columns</summary>
      <div className="col-chooser-pop" role="group" aria-label="Columns shown on this phone">
        <div className="muted col-chooser-note">Up to {phone.table.max} beside the ticker.</div>
        {phone.table.options.map((o) => {
          const on = phone.isShown(o.key);
          return (
            <label key={o.key} className={!on && full ? "locked" : undefined}>
              <input
                type="checkbox"
                checked={on}
                disabled={(on && phone.chosen.length <= 1) || (!on && full)}
                onChange={() => phone.toggle(o.key)}
              />
              {o.label}
            </label>
          );
        })}
        <button type="button" className="ghost" onClick={phone.reset}>
          Reset
        </button>
      </div>
    </details>
  );
}

function DesktopColumnChooser({
  cols,
  choice,
}: {
  cols: ColumnDef[];
  choice: ReturnType<typeof useColumnChoice>;
}) {
  return (
    <details className="col-chooser hide-sm">
      <summary>Columns</summary>
      <div className="col-chooser-pop" role="group" aria-label="Columns shown">
        {cols.map((c) => (
          <label key={c.key} className={c.locked ? "locked" : undefined}>
            <input
              type="checkbox"
              checked={choice.visible.has(c.key)}
              disabled={c.locked}
              onChange={() => choice.toggle(c.key)}
            />
            {c.label}
          </label>
        ))}
        <button type="button" className="ghost" onClick={choice.reset}>
          Reset
        </button>
      </div>
    </details>
  );
}

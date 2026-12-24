import { KeyboardEvent, useId, useState } from "react";
import { useTickerSuggest } from "../hooks/useTickerSuggest";
import { api } from "../api/client";
import { Suggestion, moveActive, resolveTicker, suggestionDetail } from "../tickerSuggest";

/** A ticker field with its own suggestion list (E10): the user's holdings and
 * watchlist first, then Yahoo's matches by symbol or company name. Free text
 * is still accepted as typed: pressing Enter with nothing highlighted, or
 * leaving the field, keeps what was typed (the parent form validates it as
 * before). Replaces the native <datalist>, which filters on the symbol only. */
export default function TickerInput({
  value,
  onChange,
  onPick,
  placeholder,
  required,
  width,
  ariaLabel = "Ticker",
  id,
  autoFocus,
  className,
  inputRef,
  onEscapeEmpty,
  resolveOnEnter,
}: {
  /** Search fields only (the global search, Research): Enter with nothing
   * highlighted turns the typed text into the ticker it means (a company
   * name takes Yahoo's first match) and calls onPick with it. The form fields
   * leave this off and keep free text as typed. */
  resolveOnEnter?: boolean;
  value: string;
  onChange: (v: string) => void;
  /** Called after a suggestion is chosen (the value is already set). */
  onPick?: (symbol: string) => void;
  placeholder?: string;
  required?: boolean;
  width?: number | string;
  ariaLabel?: string;
  id?: string;
  autoFocus?: boolean;
  className?: string;
  inputRef?: React.Ref<HTMLInputElement>;
  /** Escape pressed while the list is already closed. */
  onEscapeEmpty?: () => void;
}) {
  const uid = useId();
  const listId = `${uid}-list`;
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const suggestions = useTickerSuggest(value, open);
  const shown = open && suggestions.length > 0;
  const optionId = (i: number) => `${uid}-opt-${i}`;

  function pick(s: Suggestion) {
    onChange(s.symbol);
    setOpen(false);
    setActive(-1);
    onPick?.(s.symbol);
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) setOpen(true);
      setActive((a) => moveActive(a, e.key as "ArrowDown" | "ArrowUp", suggestions.length));
    } else if (e.key === "Enter") {
      if (shown && active >= 0 && suggestions[active]) {
        e.preventDefault();
        pick(suggestions[active]);
      } else if (resolveOnEnter) {
        e.preventDefault();
        setOpen(false);
        void resolveTicker(value, {
          known: () => api.knownTickers(),
          search: (q) => api.search(q),
        }).then((sym) => {
          if (!sym) return;
          onChange(sym);
          onPick?.(sym);
        });
      } else {
        setOpen(false); // typed text goes to the form as it is
      }
    } else if (e.key === "Escape") {
      if (open) {
        e.preventDefault();
        e.stopPropagation();
        setOpen(false);
        setActive(-1);
      } else {
        onEscapeEmpty?.();
      }
    } else if (e.key === "Tab") {
      setOpen(false);
    }
  }

  return (
    <div className={"combo" + (className ? ` ${className}` : "")} style={{ width }}>
      <input
        ref={inputRef}
        id={id}
        role="combobox"
        aria-label={ariaLabel}
        aria-expanded={shown}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={shown && active >= 0 ? optionId(active) : undefined}
        autoComplete="off"
        autoCapitalize="characters"
        spellCheck={false}
        autoFocus={autoFocus}
        required={required}
        placeholder={placeholder}
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          setOpen(true);
          setActive(-1);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => {
          setOpen(false);
          setActive(-1);
        }}
        onKeyDown={onKeyDown}
      />
      <ul
        id={listId}
        role="listbox"
        aria-label="Ticker suggestions"
        className="combo-list"
        hidden={!shown}
      >
        {shown &&
          suggestions.map((s, i) => (
            <li
              key={s.symbol}
              id={optionId(i)}
              role="option"
              aria-selected={i === active}
              className={"combo-opt" + (i === active ? " active" : "")}
              // mousedown would blur the input and close the list before the click lands
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => pick(s)}
              onMouseEnter={() => setActive(i)}
            >
              <span className="combo-main">
                <strong>{s.symbol}</strong>
                {s.known && (
                  <span className={"combo-tag " + s.known}>
                    {s.known === "holding" ? "Holding" : "Watchlist"}
                  </span>
                )}
              </span>
              {suggestionDetail(s) && <span className="combo-sub">{suggestionDetail(s)}</span>}
            </li>
          ))}
      </ul>
    </div>
  );
}

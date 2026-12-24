import { FormEvent, Ref, useState } from "react";
import { useNavigate } from "react-router";
import { researchPath } from "../globalSearch";
import TickerInput from "./TickerInput";

/** The search box (F5): picking a suggestion, or pressing Enter on typed
 * text, opens Research for that ticker. It reuses the ticker suggestions of
 * E10. */
export default function GlobalSearch({
  id,
  autoFocus,
  inputRef,
  onDone,
}: {
  id?: string;
  autoFocus?: boolean;
  inputRef?: Ref<HTMLInputElement>;
  /** After a search is opened, or Escape on an empty list (closes the phone bar). */
  onDone?: () => void;
}) {
  const [value, setValue] = useState("");
  const navigate = useNavigate();

  function go(ticker: string) {
    const t = ticker.trim();
    if (!t) return;
    navigate(researchPath(t));
    setValue("");
    // Leave the box, so "/" opens it again instead of being typed into it.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    onDone?.();
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    go(value);
  }

  return (
    <form onSubmit={submit} role="search">
      <TickerInput
        id={id}
        inputRef={inputRef}
        autoFocus={autoFocus}
        value={value}
        onChange={setValue}
        onPick={go}
        resolveOnEnter
        ariaLabel="Search for a ticker or company"
        placeholder="Search ticker or company"
        onEscapeEmpty={onDone}
      />
    </form>
  );
}

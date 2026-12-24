import { useSyncExternalStore } from "react";

import { currentChoice, setChoice, subscribeTheme, themeVersion, type ThemeChoice } from "../theme";

const OPTIONS: { value: ThemeChoice; label: string }[] = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

/** The theme switch: system (follow the device, the default), light or dark.
 * Remembered per browser (theme.ts). Three buttons in one row, wide enough
 * for a thumb. */
export default function ThemeSwitch() {
  useSyncExternalStore(subscribeTheme, themeVersion, themeVersion);
  const choice = currentChoice();
  return (
    <div className="theme-switch" role="radiogroup" aria-label="Colour theme">
      {OPTIONS.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={choice === o.value}
          className={"ghost" + (choice === o.value ? " active" : "")}
          onClick={() => setChoice(o.value)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

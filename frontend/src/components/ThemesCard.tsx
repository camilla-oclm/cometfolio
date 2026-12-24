import { parseDecimal } from "../amount";
import { FormEvent, useState } from "react";
import { api, Theme, ThemeExposure } from "../api/client";
import Icon from "./Icons";
import { fmtPct1 } from "../format";
import { useFetch } from "../hooks/useFetch";
import { ThemeDot, useThemes } from "./Themes";
import TickerDatalist from "./TickerDatalist";
import { deleteWithUndo, useVisible } from "../hooks/useDeletes";
import { ErrorNote, Hint } from "./ui";
import PhoneFold from "./PhoneFold";

/** Settings → Themes (2026-11-01): the overview of the investor's themes —
 * one compact block each: the name with its share of the book against its
 * cap, the tickers as chips (× takes one out, the inline field adds one),
 * and a pencil for rename / cap / delete. Replaces the single "Risk cluster" card
 * and its comma-separated ticker box; the everyday way to put a name in a
 * theme is its own row on the Watchlist or the Portfolio. */
export default function ThemesCard() {
  const themes = useThemes();
  // Share of the book + dead entries per theme, from the risk report.
  const risk = useFetch(() => api.risk(), []);
  const [error, setError] = useState<string | null>(null);
  const changed = () => {
    themes.reload();
    risk.reload();
  };
  // A delete waiting for its 10 seconds (F6) keeps the theme hidden, even across a refetch.
  const visibleThemes = useVisible("theme", themes.themes);
  const exposure = new Map((risk.data?.themes ?? []).map((t) => [t.id, t]));

  return (
    <PhoneFold keep="settings.themes" title={<>Themes<span className="hide-sm"> and the most you want in each</span></>} note={visibleThemes?.length || "None"}>
      <Hint label="what this does">
        Group tickers into your own themes — sector taxonomy can't see a
        cross-sector theme (photonics lands in Technology, defence in
        Industrials). A ticker is in at most one theme. Give a theme a cap
        and the Risk page, the Dashboard and every adviser digest measure its
        share of the portfolio and flag it above the cap. The quickest way to
        set a ticker's theme is its own row: ▸ on the Watchlist or the
        Portfolio. Short names read best — the chip under a ticker cuts a
        long one on a phone.
      </Hint>
      {themes.error && <ErrorNote message={themes.error} />}
      {visibleThemes.map((t) => (
        <ThemeBlock
          key={t.id}
          theme={t}
          exposure={exposure.get(t.id)}
          onChanged={changed}
          onError={setError}
        />
      ))}
      {visibleThemes.length === 0 && !themes.error && (
        <div className="muted" style={{ fontSize: 13, margin: "8px 0" }}>
          No theme yet.
        </div>
      )}
      {error && <ErrorNote message={error} />}
      <NewThemeForm onCreated={changed} onError={setError} />
      <TickerDatalist id="theme-tickers" />
    </PhoneFold>
  );
}

/** "" -> null (no cap); "70" / "70%" -> 70; anything else -> undefined. */
export function parseCap(raw: string): number | null | undefined {
  const s = raw.trim().replace(/%$/, "").trim();
  if (!s) return null;
  const n = parseDecimal(s);
  return n !== undefined && n > 0 && n <= 100 ? n : undefined;
}

const CAP_ERROR = "Cap must be a number between 0 and 100, or empty for no cap";

function ThemeBlock({
  theme: t,
  exposure,
  onChanged,
  onError,
}: {
  theme: Theme;
  exposure: ThemeExposure | undefined;
  onChanged: () => void;
  onError: (msg: string | null) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(t.name);
  const [cap, setCap] = useState(t.cap_pct != null ? String(t.cap_pct) : "");
  const [adding, setAdding] = useState("");
  const [busy, setBusy] = useState(false);
  const over = exposure != null && t.cap_pct != null && exposure.pct > t.cap_pct;

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    try {
      await fn();
      onError(null);
      onChanged();
      return true;
    } catch (err) {
      onError((err as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function save(e: FormEvent) {
    e.preventDefault();
    const capValue = parseCap(cap);
    if (capValue === undefined) return onError(CAP_ERROR);
    if (await run(() => api.updateTheme(t.id, { name: name.trim(), cap_pct: capValue }))) {
      setEditing(false);
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    const ticker = adding.trim().toUpperCase();
    if (!ticker) return;
    if (await run(() => api.assignTheme(ticker, t.id))) setAdding("");
  }

  function startEdit() {
    setName(t.name);
    setCap(t.cap_pct != null ? String(t.cap_pct) : "");
    setEditing(true);
  }

  return (
    <div className="theme-block">
      <div className="row-split" style={{ gap: 8, alignItems: "center" }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 7, minWidth: 0 }}>
          <ThemeDot color={t.color} />
          <strong className="theme-name">{t.name}</strong>
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 8, whiteSpace: "nowrap" }}>
          <span style={{ fontSize: 13, color: over ? "var(--red)" : "var(--muted)" }}>
            {exposure ? fmtPct1(exposure.pct) : "—"}
            {t.cap_pct != null ? ` / ${fmtPct1(t.cap_pct)} cap` : " · no cap"}
          </span>
          <button
            type="button"
            className="ghost"
            style={{ padding: "2px 8px" }}
            title="Rename, change the cap or delete"
            aria-label={`Edit ${t.name}`}
            onClick={() => (editing ? setEditing(false) : startEdit())}
          >
            <Icon name="edit" inline />
          </button>
        </span>
      </div>
      {editing && (
        <form className="theme-edit" onSubmit={save}>
          <input
            aria-label="Theme name"
            maxLength={60}
            value={name}
            onChange={(e) => setName(e.target.value)}
            style={{ flex: "1 1 150px" }}
          />
          <input
            aria-label="Cap %"
            inputMode="decimal"
            placeholder="cap % (none)"
            maxLength={6}
            value={cap}
            onChange={(e) => setCap(e.target.value)}
            style={{ width: 110 }}
          />
          <button type="submit" disabled={busy || !name.trim()}>
            Save
          </button>
          <button
            type="button"
            className="danger"
            disabled={busy}
            onClick={() => {
              onError("");
              deleteWithUndo({
                kind: "theme",
                id: t.id,
                label: `theme "${t.name}"`,
                detail:
                  t.tickers.length > 0
                    ? `· ${t.tickers.join(", ")} left without a theme`
                    : "· no tickers in it",
                path: `/api/themes/${t.id}`,
                onSent: onChanged,
                onError,
              });
            }}
          >
            Delete
          </button>
        </form>
      )}
      <div className="theme-members">
        {t.tickers.map((ticker) => (
          <span key={ticker} className="theme-member">
            {ticker}
            <button
              type="button"
              title={`Take ${ticker} out of ${t.name}`}
              aria-label={`Remove ${ticker} from ${t.name}`}
              disabled={busy}
              onClick={() => void run(() => api.assignTheme(ticker, null))}
            >
              ×
            </button>
          </span>
        ))}
        <form className="theme-add" onSubmit={add}>
          <input
            list="theme-tickers"
            autoComplete="off"
            aria-label={`Add a ticker to ${t.name}`}
            placeholder="+ ticker"
            value={adding}
            onChange={(e) => setAdding(e.target.value)}
          />
          {adding.trim() && (
            <button type="submit" className="ghost" disabled={busy}>
              Add
            </button>
          )}
        </form>
      </div>
      {exposure && exposure.unmatched.length > 0 && (
        <div style={{ fontSize: 12, margin: "2px 0 4px", color: "var(--amber)" }}>
          {exposure.unmatched.join(", ")} match{exposure.unmatched.length === 1 ? "es" : ""}{" "}
          nothing you hold or watch — typo or delisted? It counts as zero.
        </div>
      )}
    </div>
  );
}

function NewThemeForm({
  onCreated,
  onError,
}: {
  onCreated: () => void;
  onError: (msg: string | null) => void;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [cap, setCap] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const capValue = parseCap(cap);
    if (capValue === undefined) return onError(CAP_ERROR);
    setBusy(true);
    try {
      await api.createTheme({ name: name.trim(), cap_pct: capValue });
      setName("");
      setCap("");
      setOpen(false);
      onError(null);
      onCreated();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <div className="theme-block">
        <button type="button" className="ghost" onClick={() => setOpen(true)}>
          New theme
        </button>
      </div>
    );
  }
  return (
    <form className="theme-block theme-edit" onSubmit={submit}>
      <input
        autoFocus
        aria-label="New theme name"
        maxLength={60}
        placeholder="Name, e.g. Nuclear"
        value={name}
        onChange={(e) => setName(e.target.value)}
        style={{ flex: "1 1 150px" }}
      />
      <input
        aria-label="Cap %"
        inputMode="decimal"
        placeholder="cap % (none)"
        maxLength={6}
        value={cap}
        onChange={(e) => setCap(e.target.value)}
        style={{ width: 110 }}
      />
      <button type="submit" disabled={busy || !name.trim()}>
        Create
      </button>
      <button type="button" className="ghost" onClick={() => setOpen(false)}>
        Cancel
      </button>
    </form>
  );
}

import { ReactNode, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, Settings } from "../api/client";
import { BookBasics } from "../components/BookBasics";
import { ClaudeNotice, useClaudeStatus } from "../components/ClaudeStatus";
import { CsvImport } from "../components/ImportCsv";
import { AlphaVantageForm, CardStatus, useSave } from "../components/settingsParts";
import TransactionForm from "../components/TransactionForm";
import { ErrorNote, PageHead, Spinner } from "../components/ui";
import { announceSettings } from "../settingsEvent";

/** The page a new book opens on: the first things to set up, all on one screen
 * and none of them required. It opens by itself until something is recorded or
 * it is closed; Settings has a link back and a row for each step. */
export default function Welcome() {
  const navigate = useNavigate();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  // Trades and cash rows recorded during this visit.
  const [recorded, setRecorded] = useState(0);

  // What is saved here the shell acts on as well: the currency, and whether to
  // open on this page.
  const saved = (s: Settings) => {
    setSettings(s);
    announceSettings(s);
  };

  useEffect(() => {
    api
      .settings()
      .then(setSettings)
      .catch((e: Error) => setError(e.message));
  }, []);

  function countRecorded(n: number) {
    setRecorded((r) => r + n);
    // A book with something in it no longer opens here.
    api.settings().then(saved).catch(() => {});
  }

  async function openDashboard() {
    setLeaving(true);
    setError(null);
    try {
      if (settings?.welcome) saved(await api.updateSettings({ welcome_done: true }));
      navigate("/dashboard");
    } catch (err) {
      setError((err as Error).message);
      setLeaving(false);
    }
  }

  if (!settings) return error ? <ErrorNote message={error} /> : <Spinner />;

  return (
    <div className="welcome">
      <PageHead title="Welcome" sub="Four things to set up. None is required, and each is in Settings too.">
        {settings.welcome && (
          <button type="button" className="ghost" disabled={leaving} onClick={openDashboard}>
            Skip
          </button>
        )}
      </PageHead>
      {error && <ErrorNote message={error} />}
      <p className="welcome-about">
        <b>Cometfolio follows your investments on your own computer:</b> what you own, how it is doing against the
        market and what is coming up. It never trades. Your book stays here: only the ticker symbols go out, to look
        up prices, and your positions too if you switch the AI on.
      </p>
      <div className="panel welcome-panel">
        <ol className="welcome-steps">
          <Step
            title="Currency and benchmark"
            why="Every total is shown in this currency, and your return is compared with this index."
          >
            <BookBasics settings={settings} onSaved={setSettings} />
          </Step>
          <Step
            title="Earnings dates"
            state={settings.alphavantage_configured ? "Key saved" : "No key"}
            why={
              <>
                Report dates and call transcripts of US companies come from Alpha Vantage, with a{" "}
                <a href="https://www.alphavantage.co/support/#api-key" target="_blank" rel="noreferrer">
                  free key
                </a>
                . Prices and dividends need none.
              </>
            }
          >
            <AlphaVantageForm settings={settings} onSaved={setSettings} />
          </Step>
          <Step
            title="AI with your Claude plan"
            state={settings.llm_enabled ? "On" : "Off"}
            why="News ratings, the daily brief and the adviser. Your positions are sent to Anthropic as part of the questions."
          >
            <ConnectClaude settings={settings} onSaved={setSettings} />
          </Step>
          <Step
            title="Your first trade"
            state={recorded > 0 ? `${recorded} recorded` : settings.welcome ? "Nothing yet" : "Recorded"}
            why="Type one in, or import a statement from your broker. The price fills in from the day you pick."
          >
            <TransactionForm onSaved={() => countRecorded(1)} />
            <div className="welcome-import">
              <CsvImport onImported={(r) => countRecorded(r.imported + r.imported_cash_flows)} />
            </div>
          </Step>
        </ol>
        <div className="welcome-foot">
          <span className="muted">
            News search, alerts and the adviser&apos;s rules are in <Link to="/settings">Settings</Link>.
          </span>
          <button type="button" disabled={leaving} onClick={openDashboard}>
            Open the dashboard
          </button>
        </div>
      </div>
    </div>
  );
}

/** One row: what it is and why, the controls, and where it stands. */
function Step({
  title,
  state,
  why,
  children,
}: {
  title: string;
  state?: string;
  why: ReactNode;
  children: ReactNode;
}) {
  return (
    <li className="welcome-step">
      <div className="welcome-what">
        <h3>{title}</h3>
        <p>{why}</p>
      </div>
      <div className="welcome-how">{children}</div>
      <div className="welcome-state">{state}</div>
    </li>
  );
}

/** Claude Code is looked for only when asked to: this page opens by itself. */
function ConnectClaude({ settings, onSaved }: { settings: Settings; onSaved: (s: Settings) => void }) {
  const { status, error: statusError, loading, load } = useClaudeStatus(false);
  const { save, saving, error } = useSave(onSaved);
  const ready = status?.installed && status.logged_in;
  return (
    <>
      <div className="welcome-claude">
        {settings.llm_enabled ? (
          <button type="button" className="ghost" disabled={saving} onClick={() => void save({ llm_enabled: false })}>
            Switch the AI off
          </button>
        ) : ready ? (
          <button type="button" disabled={saving} onClick={() => void save({ llm_enabled: true })}>
            Switch the AI on
          </button>
        ) : (
          <button type="button" className="ghost" disabled={loading} onClick={() => void load()}>
            {loading ? "Looking for Claude Code…" : status ? "Look again" : "Look for Claude Code"}
          </button>
        )}
        {status && (
          <span role="status">
            {ready ? (
              <>
                Claude Code {status.version} is signed in{status.plan ? ` (${status.plan} plan)` : ""}.
              </>
            ) : (
              <>
                {status.installed ? (
                  "Claude Code is not signed in on this computer. "
                ) : (
                  <>
                    Claude Code is not on the computer that runs the app. Install it from{" "}
                    <a href="https://claude.com/claude-code" target="_blank" rel="noreferrer">
                      claude.com/claude-code
                    </a>
                    .{" "}
                  </>
                )}
                Run <code>claude</code> in a terminal there to sign in, then <code>cometfolio claude</code>.
              </>
            )}
          </span>
        )}
      </div>
      {statusError && <ErrorNote message={statusError} />}
      <CardStatus note={null} error={error} />
      <ClaudeNotice />
    </>
  );
}

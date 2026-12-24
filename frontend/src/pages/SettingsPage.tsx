import { FormEvent, useEffect, useState } from "react";
import { useLocation } from "react-router";
import { api, ClaudeStatus, Settings, SettingsUpdate } from "../api/client";
import { Field, ErrorNote, Hint, Spinner, PageHead } from "../components/ui";
import ImportCsv from "../components/ImportCsv";
import PhoneFold from "../components/PhoneFold";
import ThemesCard from "../components/ThemesCard";
import ThemeSwitch from "../components/ThemeSwitch";
import { PlanMetersNotice } from "../components/PlanMeters";
import SystemCard from "../components/SystemCard";

/** Per-card save helper: PUTs a partial update, reports state back up. */
function useSave(onSaved: (s: Settings) => void) {
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function save(patch: SettingsUpdate, doneNote = "Saved ✓") {
    setSaving(true);
    setError(null);
    setNote(null);
    try {
      onSaved(await api.updateSettings(patch));
      setNote(doneNote);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return { save, saving, note, error };
}

function CardStatus({ note, error }: { note: string | null; error: string | null }) {
  return (
    <>
      {error && <ErrorNote message={error} />}
      {note && (
        <div className="muted" role="status" style={{ fontSize: 12, marginTop: 8 }}>
          {note}
        </div>
      )}
    </>
  );
}

function resetLabel(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return ` (resets ${d.toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })})`;
}

/** What the server's Claude Code CLI says about itself: installed, signed
 * in, plan, the plan meters (and whether they could be read) and today's
 * calls. Each read starts the CLI on the server, so it loads on its own after
 * the page; the AI card and the System card share this one call. */
function useClaudeStatus() {
  const [status, setStatus] = useState<ClaudeStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load(refresh = false) {
    setLoading(true);
    setError(null);
    try {
      setStatus(await api.claudeStatus(refresh));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  return { status, error, loading, load };
}

type ClaudeStatusState = ReturnType<typeof useClaudeStatus>;

/** The AI card's status block. `pauseWhenUnreadable` is the saved switch,
 * which decides how the unreadable-meters notice reads. */
export function ClaudeStatusLine({
  status,
  error = null,
  loading = false,
  onRefresh,
  pauseWhenUnreadable,
}: {
  status: ClaudeStatus | null;
  error?: string | null;
  loading?: boolean;
  onRefresh?: () => void;
  pauseWhenUnreadable: boolean;
}) {
  if (error) return <ErrorNote message={error} />;
  if (!status) return <Spinner label="Checking Claude Code…" />;
  const problem = !status.installed
    ? "Claude Code isn't installed on the computer that runs the app — install it, then sign in there with your own Claude plan."
    : !status.logged_in
      ? "Claude Code isn't signed in on the computer that runs the app — run `claude` in a terminal there and follow its sign-in."
      : null;
  const u = status.usage;
  return (
    <div style={{ fontSize: 13, marginTop: 8, marginBottom: 12 }}>
      {problem ? (
        <ErrorNote message={problem} />
      ) : (
        <div>
          Claude Code {status.version} · signed in
          {status.plan ? ` · ${status.plan} plan` : ""}
        </div>
      )}
      <PlanMetersNotice status={status} pauseWhenUnreadable={pauseWhenUnreadable} />
      {u && (
        <div className="muted">
          Plan used: 5-hour {u.session_pct}%{resetLabel(u.session_resets_at)}
          {u.week_pct != null && (
            <>
              {" "}
              · week {u.week_pct}%{resetLabel(u.week_resets_at)}
            </>
          )}
        </div>
      )}
      <div className="muted">
        Today: {status.today.calls} call{status.today.calls === 1 ? "" : "s"} · ≈$
        {status.today.cost_usd.toFixed(2)} if it were API-billed (the plan charges nothing per
        call)
      </div>
      {onRefresh && (
        <button type="button" className="quiet-sm" disabled={loading} style={{ marginTop: 6 }} onClick={onRefresh}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      )}
    </div>
  );
}

/** What anyone switching the AI on should know first: it leans on a service
 * and on terms this app does not control. The installer's `cometfolio claude`
 * says the same (packaging/cometfolio). */
export function ClaudeNotice() {
  return (
    <p className="muted" style={{ fontSize: 12, margin: "8px 0 0" }}>
      This uses your own Claude plan through Claude Code, which you sign in to yourself; the app
      never sees your login. Anthropic&apos;s terms don&apos;t say clearly whether an app may work this
      way, so the AI features may change or be removed in a later version. Everything else works
      without them. Not made or endorsed by Anthropic.
    </p>
  );
}

/** The AI: Claude Code on the owner's plan. The switch turns every model
 * call on or off; the thresholds pause the news sweep before the plan runs
 * out, and the last switch pauses it when the meters can't be read. */
export function ClaudeCard({
  settings,
  onSaved,
  claude,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
  claude: ClaudeStatusState;
}) {
  const { save, saving, note, error } = useSave(onSaved);
  const [enabled, setEnabled] = useState(settings.llm_enabled);
  const [session, setSession] = useState(String(settings.claude_guard_session_pct));
  const [week, setWeek] = useState(String(settings.claude_guard_week_pct));
  const [pauseUnreadable, setPauseUnreadable] = useState(settings.claude_guard_pause_unreadable);
  const [emptyError, setEmptyError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    // An emptied field used to be saved as 0, which switches the pause off.
    if (!session.trim() || !week.trim()) {
      setEmptyError("Type a percentage from 0 to 100 in both pause fields. 0 means never pause.");
      return;
    }
    setEmptyError(null);
    await save({
      llm_enabled: enabled,
      claude_guard_session_pct: Number(session),
      claude_guard_week_pct: Number(week),
      claude_guard_pause_unreadable: pauseUnreadable,
    });
  }

  return (
    <PhoneFold keep="settings.ai" title="AI (Claude Code)" note={settings.llm_enabled ? "On" : "Off"} open={claude.status?.logged_in === false}>
      <Hint label="what this does">
        News ratings and deep dives, the brief, discovery, the advisor and Ask run on your own
        Claude plan through Claude Code on the computer that runs the app (no key here). Claude calls share
        your plan&apos;s 5-hour and weekly limits with your own Claude use, so the news sweep
        pauses at the thresholds below (0 = never). When a Claude Code update changes how it
        reports the meters they can&apos;t be read, and the sweep then runs without that guard
        unless &quot;Pause the sweep when the meters can&apos;t be read&quot; is on. The
        advisor&apos;s digest holds your positions: on a personal plan, keep claude.ai →
        Settings → Privacy → &quot;Help improve Claude&quot; off.
      </Hint>
      <ClaudeNotice />
      <ClaudeStatusLine
        status={claude.status}
        error={claude.error}
        loading={claude.loading}
        onRefresh={() => claude.load(true)}
        pauseWhenUnreadable={settings.claude_guard_pause_unreadable}
      />
      <form onSubmit={submit}>
        <div className="form-row" style={{ alignItems: "flex-end" }}>
          <Field label="Enabled">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
          </Field>
          <Field label="Pause news at 5-hour %">
            <input
              type="number"
              min={0}
              max={100}
              inputMode="numeric"
              style={{ width: 80 }}
              value={session}
              onChange={(e) => setSession(e.target.value)}
            />
          </Field>
          <Field label="…or weekly %">
            <input
              type="number"
              min={0}
              max={100}
              inputMode="numeric"
              style={{ width: 80 }}
              value={week}
              onChange={(e) => setWeek(e.target.value)}
            />
          </Field>
          <Field label="Pause the sweep when the meters can't be read">
            <input
              type="checkbox"
              checked={pauseUnreadable}
              onChange={(e) => setPauseUnreadable(e.target.checked)}
            />
          </Field>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
      {emptyError && <ErrorNote message={emptyError} />}
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

function NewsWebCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [enabled, setEnabled] = useState(settings.news_web_enabled);
  const { save, saving, note, error } = useSave(onSaved);

  async function submit(e: FormEvent) {
    e.preventDefault();
    await save({ news_web_enabled: enabled });
  }

  return (
    <PhoneFold keep="settings.news" title="News web search" note={settings.news_web_enabled ? "On" : "Off"}>
      <Hint label="what this does">
        Powers the News page and discovery: searches free news feeds (Bing News, Yahoo Finance)
        and reads each article straight from its site. No key and no AI.
      </Hint>
      <form onSubmit={submit}>
        <div className="form-row">
          <Field label="Enabled">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
          </Field>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

function AlphaVantageCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [key, setKey] = useState("");
  const { save, saving, note, error } = useSave(onSaved);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!key.trim()) return;
    await save({ alphavantage_api_key: key.trim() });
    setKey("");
  }

  return (
    <PhoneFold keep="settings.earnings" title={<>Earnings calendar<span className="hide-sm"> (Alpha Vantage)</span></>} note={settings.alphavantage_configured ? "Set" : "Not set"}>
      <Hint label="what this does">
        Feeds known report dates into the advisor digests and the
        holdings/watchlist rows — one free API call per day for the whole
        calendar (the free tier allows 25/day). Claim a free key at
        alphavantage.co. US listings only; European names simply carry no
        date. The key is stored only in your local database and never shown
        again.
      </Hint>
      <form onSubmit={submit}>
        <div className="form-row">
          <Field label={<>API key {settings.alphavantage_configured ? "(configured)" : "(not set)"}</>} style={{ flex: 1, minWidth: 220 }}>
            <input
              type="password"
              autoComplete="off"
              placeholder={
                settings.alphavantage_configured
                  ? "Configured — paste a new key to replace"
                  : "Paste your Alpha Vantage API key"
              }
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
          </Field>
          <button type="submit" disabled={saving || !key.trim()}>
            {saving ? "Saving…" : "Save"}
          </button>
          {settings.alphavantage_configured && (
            <button
              type="button"
              className="danger"
              disabled={saving}
              title="Forget the stored API key (the cached calendar stays until it goes stale)"
              onClick={() => save({ alphavantage_api_key: "" }, "Key cleared.")}
            >
              Clear key
            </button>
          )}
        </div>
      </form>
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

const FALLBACK_LEVELS = ["low", "medium", "high", "xhigh", "max"];

function ModelRow({
  label,
  model,
  think,
  models,
  supported,
  disabled,
  onModel,
  onThink,
}: {
  label: string;
  model: string;
  think: string;
  models: string[];
  supported: Record<string, string[]>;
  disabled: boolean;
  onModel: (v: string) => void;
  onThink: (v: string) => void;
}) {
  return (
    <div className="form-row model-row" style={{ alignItems: "flex-end" }}>
      <Field label={label} style={{ minWidth: 70 }}>

      </Field>
      <Field label="Model">
        <select value={model} disabled={disabled} onChange={(e) => onModel(e.target.value)}>
          {!(model in supported) && <option value={model}>{model}</option>}
          {models.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Reasoning">
        <select value={think} disabled={disabled} onChange={(e) => onThink(e.target.value)}>
          {(supported[model] ?? FALLBACK_LEVELS).map((l) => (
            <option key={l} value={l}>
              {l}
            </option>
          ))}
        </select>
      </Field>
    </div>
  );
}

function ModelCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const { save, saving, note, error } = useSave(onSaved);
  const models = Object.keys(settings.supported_models);
  return (
    <PhoneFold keep="settings.models" title="Models & reasoning">
      <Hint label="what this does">
        The Claude model and thinking effort for each feature — News (sentiment, deep dive,
        the sweep, the brief, discovery), the Advisor reports and Ask the advisor can run on
        different models. Higher reasoning is slower but deeper and uses more of your plan.
        Saved as you change them.
      </Hint>
      <ModelRow
        label="News"
        model={settings.news_model}
        think={settings.news_think}
        models={models}
        supported={settings.supported_models}
        disabled={saving}
        onModel={(v) => save({ news_model: v })}
        onThink={(v) => save({ news_think: v })}
      />
      <ModelRow
        label="Advisor"
        model={settings.advisor_model}
        think={settings.advisor_think}
        models={models}
        supported={settings.supported_models}
        disabled={saving}
        onModel={(v) => save({ advisor_model: v })}
        onThink={(v) => save({ advisor_think: v })}
      />
      <ModelRow
        label="Ask"
        model={settings.ask_model}
        think={settings.ask_think}
        models={models}
        supported={settings.supported_models}
        disabled={saving}
        onModel={(v) => save({ ask_model: v })}
        onThink={(v) => save({ ask_think: v })}
      />
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

function CoreHoldingsCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [value, setValue] = useState(settings.core_holdings);
  const { save, saving, note, error } = useSave(onSaved);

  // Reflect the server's normalization ("btc-usd , x" -> "BTC-USD, X").
  useEffect(() => setValue(settings.core_holdings), [settings.core_holdings]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    await save({ core_holdings: value });
  }

  return (
    <PhoneFold keep="settings.core" title={<>Core holdings<span className="hide-sm"> (advice-exempt)</span></>} note={settings.core_holdings.trim() || "None"}>
      <Hint label="what this does">
        Deliberate long-term positions you manage yourself — e.g. BTC-USD.
        They stay in every dashboard, risk figure and advisor digest (the
        adviser must see your whole book), but every lens is told to weigh
        them as context only: no buy/trim/exit calls on them, and they stay
        out of report bottom lines. Comma-separated tickers; empty means
        everything is in scope.
      </Hint>
      <form onSubmit={submit}>
        <div className="form-row">
          <Field label="Tickers" style={{ flex: 1, minWidth: 220 }}>
            <input
              type="text"
              autoComplete="off"
              placeholder="e.g. BTC-USD"
              value={value}
              onChange={(e) => setValue(e.target.value)}
            />
          </Field>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

function InvestorPolicyCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [value, setValue] = useState(settings.investor_policy);
  const { save, saving, note, error } = useSave(onSaved);

  useEffect(() => setValue(settings.investor_policy), [settings.investor_policy]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    await save({ investor_policy: value });
  }

  return (
    <PhoneFold keep="settings.policy" title={<>Investor policy<span className="hide-sm"> (the adviser's mandate)</span></>} note={settings.investor_policy.trim() ? "Set" : "Not set"}>
      <Hint label="what this does">
        Your standing mandate in your own words — risk tolerance, max single
        position weight, sector caps, cash floor, themes to avoid. It leads
        every advisor digest as INVESTOR POLICY, and the lenses are told to
        size within it and flag any breach explicitly instead of re-guessing
        your risk appetite each run. Empty means no stated mandate.
      </Hint>
      <form onSubmit={submit}>
        <Field label="Policy">
          <textarea
            rows={5}
            maxLength={2000}
            placeholder={"e.g. Max 10% in any single position.\nKeep ≥ $200 cash.\nNo leveraged ETFs, no crypto beyond BTC."}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        </Field>
        <div className="form-row" style={{ marginTop: 8 }}>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

function TradeSlotsCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [budget, setBudget] = useState(settings.trade_slots_per_month);
  const [resetDay, setResetDay] = useState(settings.trade_slots_reset_day);
  const { save, saving, note, error } = useSave(onSaved);

  useEffect(() => setBudget(settings.trade_slots_per_month), [settings.trade_slots_per_month]);
  useEffect(() => setResetDay(settings.trade_slots_reset_day), [settings.trade_slots_reset_day]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    await save({ trade_slots_per_month: budget.trim(), trade_slots_reset_day: resetDay.trim() });
  }

  return (
    <PhoneFold keep="settings.slots" title={<>Trade slots<span className="hide-sm"> (the broker's free-trade allowance)</span></>} note={settings.trade_slots_per_month ? `${settings.trade_slots_per_month} a month` : "Off"}>
      <Hint label="what this does">
        How many commission-free trades your broker gives you per period, and
        the day of the month the allowance renews. The app counts the
        period's recorded buys and sells against it (resting orders count as
        one more each when they fill) and shows the counter on the Today
        panel and the Open orders panel; every advisor digest carries the same
        line, so the lenses size and batch within the free slots instead of
        guessing. Leave the budget empty to turn the counter off.
      </Hint>
      <form onSubmit={submit}>
        <div className="form-row">
          <Field label="Free trades per period">
            <input
              type="number"
              min="1"
              max="999"
              step="1"
              placeholder="e.g. 10"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
              style={{ width: 120 }}
            />
          </Field>
          <Field label="Renews on day of month">
            <input
              type="number"
              min="1"
              max="28"
              step="1"
              placeholder="1"
              value={resetDay}
              onChange={(e) => setResetDay(e.target.value)}
              style={{ width: 120 }}
            />
          </Field>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

function ConductCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [minimum, setMinimum] = useState(settings.conduct_min_trade_amount);
  const { save, saving, note, error } = useSave(onSaved);
  useEffect(() => setMinimum(settings.conduct_min_trade_amount), [settings.conduct_min_trade_amount]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    await save({ conduct_min_trade_amount: minimum.trim() });
  }

  return (
    <PhoneFold keep="settings.conduct" title={<>Conduct<span className="hide-sm"> (the journal's audit, checked live)</span></>} note={settings.conduct_min_trade_amount ? `min. ${settings.conduct_min_trade_amount}` : "No minimum"}>
      <Hint label="what this does">
        The Portfolio page's Conduct card checks the last 90 days of trades
        for round trips, chasing, the disposition effect, churn and fee drag
        on its own. The one habit it needs a number for is small adds: set
        the soft minimum per trade (in your base currency) and a buy under
        it is flagged — on the card, on the Placed / Filled form before you
        write, and in the Moves and Journal digests. Empty turns that check off.
      </Hint>
      <form onSubmit={submit}>
        <div className="form-row">
          <Field label="Soft minimum per trade">
            <input
              type="number"
              min="0"
              step="any"
              placeholder="e.g. 200"
              value={minimum}
              onChange={(e) => setMinimum(e.target.value)}
              style={{ width: 140 }}
            />
          </Field>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
      <CardStatus note={note} error={error} />
    </PhoneFold>
  );
}

function DiscordCard({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [enabled, setEnabled] = useState(settings.discord_alerts_enabled);
  const [reminder, setReminder] = useState(settings.earnings_reminder_enabled);
  const [url, setUrl] = useState("");
  const [testing, setTesting] = useState(false);
  const [testNote, setTestNote] = useState<string | null>(null);
  const { save, saving, note, error } = useSave(onSaved);

  async function submit(e: FormEvent) {
    e.preventDefault();
    await save({
      discord_alerts_enabled: enabled,
      earnings_reminder_enabled: reminder,
      ...(url.trim() ? { discord_webhook_url: url.trim() } : {}),
    });
    setUrl("");
  }

  async function sendTest() {
    setTesting(true);
    setTestNote(null);
    try {
      await api.testDiscord();
      setTestNote("Test message sent — check your Discord channel.");
    } catch (err) {
      setTestNote((err as Error).message);
    } finally {
      setTesting(false);
    }
  }

  return (
    <PhoneFold keep="settings.discord" title="Discord alert notifications" note={settings.discord_alerts_enabled && settings.discord_configured ? "On" : "Off"}>
      <Hint label="what this does">
        Pushes price/move alerts to a Discord channel the moment they trigger,
        even with no browser open, and one message when a One Button run
        finishes or fails (not when you stop it). In Discord: channel settings
        → Integrations → Webhooks → copy the webhook URL. The URL is stored
        only in your local database and never shown again. With the earnings reminder on, one
        message goes out around 9:00 on the day before a holding reports
        (from the stored earnings calendar), naming every holding that
        reports the next day.
      </Hint>
      <form onSubmit={submit}>
        <div className="form-row">
          <Field label="Enabled">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
          </Field>
          <Field label="Earnings reminder">
            <input
              type="checkbox"
              checked={reminder}
              onChange={(e) => setReminder(e.target.checked)}
            />
          </Field>
          <Field label={<>Webhook URL {settings.discord_configured ? "(configured)" : "(not set)"}</>} style={{ flex: 1, minWidth: 220 }}>
            <input
              type="password"
              autoComplete="off"
              placeholder={
                settings.discord_configured
                  ? "Configured — paste a new URL to replace"
                  : "https://discord.com/api/webhooks/…"
              }
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </Field>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
          {settings.discord_configured && (
            <>
              <button type="button" disabled={testing} onClick={sendTest}>
                {testing ? "Sending…" : "Send test"}
              </button>
              <button
                type="button"
                className="danger"
                disabled={saving}
                title="Forget the stored webhook URL"
                onClick={() => save({ discord_webhook_url: "" }, "Webhook cleared.")}
              >
                Clear
              </button>
            </>
          )}
        </div>
      </form>
      <CardStatus note={testNote ?? note} error={error} />
    </PhoneFold>
  );
}

export default function SettingsPage() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const claude = useClaudeStatus();
  const { hash } = useLocation();

  useEffect(() => {
    api
      .settings()
      .then(setSettings)
      .catch((e: Error) => setError(e.message));
  }, []);

  return (
    <>
      <PageHead title="Settings" />
      <div className="settings-page">
      <h2 className="section-title">Appearance and data</h2>
      <div className="panel fold-group">
        <div
          className="setting-line"
          title="System follows your device and changes with it. The choice is kept in this browser only; the share card keeps its own look."
        >
          <h3>Colour theme</h3>
          <ThemeSwitch />
        </div>
        <ImportCsv target={hash === "#import"} />
      </div>
      {error ? (
        <div className="panel">
          <ErrorNote message={error} />
        </div>
      ) : !settings ? (
        <div className="panel">
          <Spinner label="Loading settings…" />
        </div>
      ) : (
        <>
          {/* Lists of rows that say their state and open on a tap
              (2026-12-24): what feeds the app, the rules the adviser works
              under, and where alerts go with the server's own state. */}
          <h2 className="section-title">Integrations</h2>
          <div className="panel fold-group">
          <ClaudeCard settings={settings} onSaved={setSettings} claude={claude} />
          <NewsWebCard settings={settings} onSaved={setSettings} />
          <ModelCard settings={settings} onSaved={setSettings} />
          <AlphaVantageCard settings={settings} onSaved={setSettings} />
          </div>
          <h2 className="section-title">The adviser's rules</h2>
          <div className="panel fold-group">
          <InvestorPolicyCard settings={settings} onSaved={setSettings} />
          <TradeSlotsCard settings={settings} onSaved={setSettings} />
          <ConductCard settings={settings} onSaved={setSettings} />
          <ThemesCard />
          <CoreHoldingsCard settings={settings} onSaved={setSettings} />
          </div>
          <h2 className="section-title">Notifications and system</h2>
          <div className="panel fold-group">
          <DiscordCard settings={settings} onSaved={setSettings} />
          <SystemCard
            claude={claude.status}
            claudeError={claude.error}
            pauseWhenUnreadable={settings.claude_guard_pause_unreadable}
          />
          </div>
        </>
      )}
      </div>
    </>
  );
}

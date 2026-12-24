import { Suspense, useEffect, useRef, useState } from "react";
import { NavLink, useLocation } from "react-router";
import AppRoutes from "./AppRoutes";
import { api, AlertSummary, Settings } from "./api/client";
import { fmtMoney, setBaseCurrency } from "./format";
import { alertConditionText } from "./alertText";
import Logo from "./components/Logo";
import Icon from "./components/Icons";
import GlobalSearch from "./components/GlobalSearch";
import UndoToasts, { useDeleteLifecycle } from "./components/UndoToasts";
import { shouldOpenSearch } from "./globalSearch";
import { Field, Spinner } from "./components/ui";
import { pageTitle } from "./txRules";
import { baseChangeMessage } from "./cashLedger";
import { NAV, NAV_GROUPS } from "./nav";

/** The phone's bottom tab bar: the four pages used most on the phone
 * (Research took News's place on 2026-12-23); the rest are in the More sheet. */
const TABS = ["/dashboard", "/portfolio", "/advisor", "/research"];

const ALERT_POLL_MS = 120_000;

export default function App() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [alertSummary, setAlertSummary] = useState<AlertSummary | null>(null);
  // Mobile nav drawer (the sidebar, slid in over a backdrop on small screens).
  const [menuOpen, setMenuOpen] = useState(false);
  // The base-currency change waits for a yes (A8): what is not converted is named.
  const [pendingBase, setPendingBase] = useState<{ to: string; message: string } | null>(null);
  const location = useLocation();
  // Alert ids already shown as a browser notification this session.
  // Keyed by id + trigger time: a re-armed alert reuses its id but gets a new
  // triggered_at, and each distinct trigger event should notify once.
  const notifiedAlerts = useRef<Set<string>>(new Set());

  // Pending deletes are sent when the route changes or the page goes away (F6).
  const deleteEpoch = useDeleteLifecycle();

  // The phone's search bar (F5): opened by the magnifier in the top bar.
  const [searchOpen, setSearchOpen] = useState(false);

  useEffect(() => {
    setMenuOpen(false);
    setSearchOpen(false);
  }, [location.pathname]);

  // "/" jumps to the search: the sidebar box on a desktop, the bar on a phone.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!shouldOpenSearch({ key: e.key, ctrlKey: e.ctrlKey, metaKey: e.metaKey, altKey: e.altKey, defaultPrevented: e.defaultPrevented, target: e.target as HTMLElement | null })) return;
      e.preventDefault(); // the "/" must not be typed into the box
      if (window.matchMedia("(max-width: 800px)").matches) setSearchOpen(true);
      else document.getElementById("global-search")?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // One tab title per page ("Watchlist · Portfolio"), from the NAV labels.
  useEffect(() => {
    document.title = pageTitle(NAV.find((n) => location.pathname.startsWith(n.to))?.label);
  }, [location.pathname]);

  // Escape closes the phone's More sheet, like every other overlay.
  useEffect(() => {
    if (!menuOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setMenuOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [menuOpen]);

  useEffect(() => {
    document.body.classList.toggle("no-scroll", menuOpen);
    return () => document.body.classList.remove("no-scroll");
  }, [menuOpen]);

  useEffect(() => {
    // Growing past the breakpoint (e.g. phone rotation) closes the drawer so
    // the backdrop and scroll lock can't linger on desktop.
    const mq = window.matchMedia("(min-width: 801px)");
    const close = () => mq.matches && setMenuOpen(false);
    mq.addEventListener("change", close);
    return () => mq.removeEventListener("change", close);
  }, []);

  useEffect(() => {
    let timer: number | undefined;
    let cancelled = false;

    async function poll() {
      try {
        const s = await api.alertsSummary();
        if (cancelled) return;
        setAlertSummary(s);
        if (typeof Notification !== "undefined" && Notification.permission === "granted") {
          for (const t of s.latest) {
            const key = `${t.id}:${t.triggered_at}`;
            if (notifiedAlerts.current.has(key)) continue;
            notifiedAlerts.current.add(key);
            try {
              new Notification(`${t.ticker} alert fired`, {
                body:
                  alertConditionText(t.rule, t.threshold, t.currency) +
                  (t.triggered_price != null
                    ? ` — now ${fmtMoney(t.triggered_price, t.currency)}`
                    : ""),
              });
            } catch {
              // Some platforms (e.g. Android Chrome) throw on the Notification
              // constructor; degrade to the in-app badge instead of aborting
              // the whole poll and silently dropping every later alert.
            }
          }
        }
      } catch {
        // Backend unreachable: the badge simply stays as-is.
      }
      if (!cancelled) timer = window.setTimeout(poll, ALERT_POLL_MS);
    }

    poll();
    // The Alerts panel acknowledges triggers; refresh the badge right away.
    const onSeen = () => setAlertSummary((s) => (s ? { ...s, unseen: 0, latest: [] } : s));
    window.addEventListener("alerts-seen", onSeen);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      window.removeEventListener("alerts-seen", onSeen);
    };
  }, []);

  useEffect(() => {
    api
      .settings()
      .then((s) => {
        setBaseCurrency(s.base_currency);
        setSettings(s);
      })
      .catch(() => {
        // Backend unreachable: render with defaults; pages surface errors.
        setSettings({
          base_currency: "USD",
          supported_currencies: ["USD", "EUR"],
          benchmark: "SPY",
          news_web_enabled: false,
          llm_enabled: false,
          alphavantage_configured: false,
          news_model: "claude-haiku-5-5",
          news_think: "medium",
          advisor_model: "claude-sonnet-5-6",
          advisor_think: "high",
          ask_model: "claude-opus-5-6",
          ask_think: "high",
          supported_models: {},
          claude_guard_session_pct: 80,
          claude_guard_week_pct: 85,
          claude_guard_pause_unreadable: false,
          discord_alerts_enabled: false,
          discord_configured: false,
          earnings_reminder_enabled: false,
          core_holdings: "",
          investor_policy: "",
          trade_slots_per_month: "",
          trade_slots_reset_day: "",
          conduct_min_trade_amount: "",
          tax_currency: "USD",
          tax_currency_follows_base: true,
          tax_method: "average",
        });
      });
  }, []);

  async function askCurrency(ccy: string) {
    if (!settings || ccy === settings.base_currency) return;
    let items: { key: string; label: string; value: number }[] = [];
    try {
      items = (await api.baseCurrencyImpact()).items;
    } catch {
      // The list is only for the message; ask anyway.
    }
    setPendingBase({ to: ccy, message: baseChangeMessage(settings.base_currency, ccy, items) });
  }

  async function changeCurrency(ccy: string) {
    try {
      await api.updateSettings({ base_currency: ccy });
    } finally {
      // Every page's money values depend on the base currency — a full reload
      // refreshes them all consistently. Reload even on failure so it re-reads
      // the actual (unchanged) base and the select can't be left showing a
      // currency the figures aren't in.
      window.location.reload();
    }
  }

  if (!settings) return null;

  const unseen = alertSummary?.unseen ?? 0;
  // The phone's top bar names the page (review F5): every page opened on the
  // same brand bar and looked alike one scroll down.
  const page = NAV.find((n) => location.pathname.startsWith(n.to))?.label ?? "Portfolio";

  return (
    <>
      <header className="topbar">
        <div className="brand">
          <Logo size={22} />
          <span className="topbar-page">{page}</span>
        </div>
        <button
          type="button"
          className="gsearch-btn"
          aria-label="Search for a ticker"
          onClick={() => setSearchOpen(true)}
        >
          <Icon name="research" />
        </button>
      </header>
      {searchOpen && (
        <>
          <div className="gsearch-scrim" aria-hidden="true" onClick={() => setSearchOpen(false)} />
          <div className="gsearch-overlay">
            <GlobalSearch autoFocus onDone={() => setSearchOpen(false)} />
            <button type="button" className="ghost" onClick={() => setSearchOpen(false)}>
              Close
            </button>
          </div>
        </>
      )}
      <div
        className={"backdrop" + (menuOpen ? " show" : "")}
        aria-hidden="true"
        onClick={() => setMenuOpen(false)}
      />
      <nav className={"sidebar" + (menuOpen ? " open" : "")}>
        <div className="brand">
          <Logo size={28} />
          <span>
            Comet<em>folio</em>
          </span>
        </div>
        <div className="gsearch-side">
          <GlobalSearch id="global-search" />
        </div>
        {NAV_GROUPS.map((g) => (
          <div key={g.label || "misc"} className="nav-group">
            {g.label && <div className="nav-group-label">{g.label}</div>}
            {g.items.map((n) => (
              <NavLink
                key={n.to}
                to={n.to}
                className={({ isActive }) =>
                  "nav-link" + (isActive ? " active" : "") + (TABS.includes(n.to) ? " in-tabs" : "")
                }
              >
                <Icon name={n.icon} />
                {n.label}
                {n.to === "/watchlist" && unseen > 0 && (
                  <span className="nav-badge" title="Fired alerts you have not seen yet">
                    {unseen}
                  </span>
                )}
              </NavLink>
            ))}
          </div>
        ))}
        <div className="foot">
          <Field label="Base currency" style={{ marginBottom: 10 }}>
            <select
              value={settings.base_currency}
              onChange={(e) => askCurrency(e.target.value)}
            >
              {settings.supported_currencies.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </Field>
          Market data via Yahoo Finance.
          <br />
          For research only — not financial advice.
        </div>
      </nav>
      {pendingBase && (
        <div className="modal-backdrop" onClick={() => setPendingBase(null)}>
          <div
            className="modal"
            role="dialog"
            aria-modal="true"
            aria-label="Change the base currency"
            onClick={(e) => e.stopPropagation()}
          >
            <p>{pendingBase.message}</p>
            <div className="modal-actions">
              <button type="button" className="ghost" onClick={() => setPendingBase(null)}>
                Keep {settings.base_currency}
              </button>
              <button type="button" onClick={() => changeCurrency(pendingBase.to)}>
                Change to {pendingBase.to}
              </button>
            </div>
          </div>
        </div>
      )}
      <main className="main">
        <Suspense key={deleteEpoch} fallback={<Spinner label="Loading…" />}>
          <AppRoutes />
        </Suspense>
      </main>
      <UndoToasts />
      <nav className="tabbar" aria-label="Pages">
        {NAV.filter((n) => TABS.includes(n.to)).map((n) => (
          <NavLink
            key={n.to}
            to={n.to}
            className={({ isActive }) => "tab" + (isActive ? " active" : "")}
          >
            <Icon name={n.icon} />
            <span>{n.label}</span>
          </NavLink>
        ))}
        <button
          type="button"
          // Lit too while the page on screen is one of the sheet's.
          className={"tab" + (menuOpen || !TABS.some((t) => location.pathname.startsWith(t)) ? " active" : "")}
          aria-label={menuOpen ? "Close menu" : "More pages"}
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen((o) => !o)}
        >
          <Icon name="more" />
          <span>More</span>
          {unseen > 0 && <span className="alert-dot" />}
        </button>
      </nav>
    </>
  );
}

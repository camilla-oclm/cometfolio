# Cometfolio

**A self-hosted tracker for your investments, with an AI adviser that has to show its record.**
It runs on your own computer or a Raspberry Pi. Your trades stay in one SQLite file on that machine.

![The dashboard on a desktop: total value, returns, the adviser's open calls and performance against the S&P 500](docs/images/dashboard.png)

<p align="center">
  <img src="docs/images/phone-dashboard.png" alt="The dashboard on a phone" width="260">
  <img src="docs/images/phone-advisor.png" alt="The adviser's open suggestions on a phone" width="260">
  <img src="docs/images/phone-research.png" alt="Researching a stock on a phone" width="260">
</p>

<p align="center"><sub>Demo data. The trades, the calls and the texts are made up.</sub></p>

> **Not financial advice.** This is a research tool. The adviser is a language model reading your own
> numbers: it can be wrong, and nothing here places an order.

## What it does

| Page | What you get |
|---|---|
| **Dashboard** | Total value, today's move, profit and loss split into price and currency, time-weighted and money-weighted returns, performance against a benchmark, and what moved it. |
| **Portfolio** | Trades, dividends and share grants, typed or imported from a CSV (Revolut or a plain format). Average cost, splits, dividends to confirm, income by month, open orders. |
| **Watchlist** | Names you follow with a target, an entry zone and an exit level, and alerts on price, on the day's move or against your own cost. Alerts can go to Discord. |
| **Research** | One stock in depth: a chart with averages, bands, RSI and MACD, support and resistance, fundamentals, analysts, news and its mood. |
| **News** | Free news feeds, a mood rating per article, and one brief per stock across all of its articles. |
| **Adviser** | A risk review, one ranked list of trims and buys, and a quarterly letter. Every suggestion is stored and scored. |
| **Risk** | Volatility, drawdown, beta, concentration, and your own themes against the caps you set. |
| **Goal** | A target, a deposit plan that can step up over time, plan against actual, and three projections. |
| **Tax** | A yearly summary of sales, dividends and fees by average cost or first in, first out, with a CSV. |
| **Calendar** | Earnings, dividends, central bank and inflation dates, and the adviser's deadlines. |

[`docs/reference.html`](docs/reference.html) is the full manual: every panel, every rule and what to do when something
looks wrong. Open it in a browser.

## What is different about the adviser

- **It is graded.** Each commitment (buy, trim, exit) is stored with its price and date, and scored against what
  happened next, whether you acted on it or not.
- **There is a shadow book.** A dashed line on the performance chart shows the portfolio that followed every call, so
  "with advice" and "without" sit on the same axis.
- **Its numbers are checked.** The app does the arithmetic and the model reads the result. A price level that matches
  neither one the app computed nor one you stated is dropped.
- **You can argue.** Dispute a call, and the next report must answer you: keep it, change it or withdraw it.
- **It stays quiet when nothing changed.** One button runs the whole chain, and each step skips itself when there is
  nothing new to say.

## Install

> **Early version.** There is no ready-made download yet; it comes with the first release. Until then you build the
> installer yourself, which also needs Node 22.12 or newer.

On Linux with systemd (tested on Ubuntu, Fedora and Arch; x86-64 or 64-bit ARM), in a terminal:

```bash
git clone https://github.com/camilla-oclm/cometfolio.git && cd cometfolio
packaging/build-release.sh   # makes the installer in dist/
dist/install.sh
```

It needs no root and installs into your home folder only, with its own copy of Python. It adds the app to your menu,
keeps it running in the background, and asks whether you want the AI features and the app on your phone. It then opens
on a welcome page: currency and benchmark, the optional parts below, and a first trade, typed in or from a CSV like
this one:

```csv
date,ticker,type,quantity,price,fees,notes
2025-06-02,VOO,BUY,2,520.10,1.00,first buy
```

| Command | What it does |
|---|---|
| `cometfolio` | Opens the app |
| `cometfolio status` | Is it running, where is it, when was the last backup |
| `cometfolio claude` | Connects the AI features to your own Claude plan |
| `cometfolio phone`, `cometfolio phone off` | Opens the app on your phone too, and stops that |
| `cometfolio backup`, `cometfolio restore` | Saves a copy of your data, puts one back |
| `cometfolio update` | Installs the latest version, once there are releases (`--from FILE` for one you built). If it does not start, the old version and your data are put back |
| `cometfolio uninstall` | Removes the app and keeps your data (`--delete-data` removes both) |

Your data is in `~/.local/share/cometfolio`, apart from the program. The app backs it up there once a day and keeps the
last 14 copies; an update saves one more first, and the last 3 of those are kept. Backups you make yourself stay until
you delete them.

### On your phone

`cometfolio phone` opens the app on your phone through [Tailscale](https://tailscale.com), a private network between your
own devices (free for personal use). Install Tailscale on the computer and on the phone, signed in with the same account,
run the command, and point the phone's camera at the code it prints.

- **Only your own Tailscale account gets in,** also when other people share your Tailscale network. Nothing is put on the
  open internet.
- It works while the computer is on and you are logged in.
- The address needs a certificate, and certificates are listed in public: the computer's name in your Tailscale network can
  be seen there. The command says so and asks first.

To run the app on a Raspberry Pi instead, always on, follow [`deploy/README.md`](deploy/README.md).

### The optional parts

- **AI features** (news ratings, briefs, the adviser) run through [Claude Code](https://claude.com/claude-code), installed
  and signed in on the same machine with your own Claude plan. The app starts the `claude` program; it never reads
  your login. A full run uses a good part of a plan's five-hour allowance, so the app shows the meters and pauses the
  news work at a limit you set. Everything else works without it.
  **This part may change or go away:** Anthropic's terms don't say clearly whether an app may work this way, so a later
  version may have to remove it. This project is not made or endorsed by Anthropic.
- **Earnings dates** need a free [Alpha Vantage](https://www.alphavantage.co) key.
- **Discord messages** need a webhook address.

All three are set on the Settings page (the first two on the welcome page as well) and stored in the local database.

## Before you run it

- **There is no login.** The app is for one person on a private machine or network (it was built for
  [Tailscale](https://tailscale.com)). Never put it on the open internet. It answers its own machine only, until you run
  `cometfolio phone`, or list the host names it may answer in `PORTFOLIO_ALLOWED_HOSTS` yourself
  ([how](deploy/README.md)). An empty value allows any name.
- **Prices come from Yahoo Finance** through [yfinance](https://github.com/ranaroussi/yfinance), an unofficial library
  meant for personal use. Quotes can be late, missing or wrong.
- **News comes from other people's sites.** With the news switch on, the app reads public feeds and the pages they link
  to, and keeps the text in your own database for your own use. It is off until you turn it on; whether it fits those
  sites' terms where you live is yours to check.
- **With the AI on, your positions are sent to Anthropic** as part of the prompt, under your own account's privacy settings.
- **The tax page is a working aid,** not a tax return.

## How it is built

- **Backend:** Python, FastAPI, SQLAlchemy and Alembic on SQLite. The accounting (average cost, FIFO lots, splits,
  currencies, returns) is plain code with no AI in it.
- **Frontend:** React, TypeScript and ECharts, built with Vite. Light and dark themes, and its own phone layout.
- **Tests:** about 2200 in all, which CI runs on every pull request. They use no network and never start a real AI call.

```
backend/app/services/   the logic: portfolio, tax lots, risk, goal, news, advice and its scorecard
backend/app/routers/    the HTTP API
frontend/src/pages/     one file per page
packaging/              the installer, the cometfolio command and the release builder
deploy/                 the scripts for a small server, with backups and a way back
docs/reference.html     the manual
```

To work on it you need Python 3.13 and Node 22.12 or newer: `./setup.sh` once, then `./run.sh`.
Then open **http://127.0.0.1:5173**. `packaging/build-release.sh` makes a release in `dist/`, and `packaging/test-install.sh` tries it
on a clean system in Podman.

Run the tests with `cd backend && .venv/bin/python -m pytest` and `npm --prefix frontend test`.

Dates and short codes in the comments (for example "review F8") point at the project's private design notes, which are
not part of this copy.

## License

[MIT](LICENSE). Made by [Plum Comet Labs](https://plumcometlabs.com).

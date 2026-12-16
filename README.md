Outlined below is an algorthimic trading system with the goal of making a profit trading US equities / ETFs at a reasonable return while providing live metrics to an html dashboard and daily updates to investors.

Plan
1. Create data pulling file that creates a pandas dataframe of a universe of stocks from strategy file. Take in Alpaca and yfinance
2. strategy file that runs backtest, outlines what to trade, presents backtesting results
3. orders file that files orders with Alpaca, saves record of those orders to .csv or other saving system
4. risk management file that limits portfolio to a maximum loss and drawdown before selling all stocks / stocks at loss
5. dashboard file that shows current results on html website, ytd, full year, and by stock comparison
6. notification file that sends messages to my phone with daily results

Extra
- is there a way to host this data in the cloud?
- can I personalize the dashboard per investor?
    - can I model in what it would look like for those investors given fees?

## Setup

1. `pip install -r requirements.txt`
2. `pip install -e .` — installs `src` and `tests` as importable packages (see `pyproject.toml`), so `from src.data.market_data import get_bars` and `from tests.donchian.donchian import ...` work no matter where a script is run from.
3. Copy `.env.example` to `.env` and fill in your real Alpaca API key/secret (required) and, optionally, an `NTFY_TOPIC` for push notifications — see `.env.example` for details on each. `.env` is git-ignored — never commit real credentials. Running via GitHub Actions instead of locally uses the same values, stored as repo Secrets rather than a `.env` file (see "Automation" below).

## Project Structure

```
src/
  config.py           # loads .env, builds the shared Alpaca clients (get_alpaca_client for data,
                       # get_alpaca_trading_client for orders), the ALPACA_PAPER paper/live flag,
                       # and the optional NTFY_TOPIC notification setting
  bar_config.py        # BAR_CONFIG: per-interval constants (annualization, walk-forward retrain cadence)
  data/
    market_data.py      # get_bars(): unified yfinance/Alpaca data fetcher, same output shape either way
  backtest/
    costs.py            # apply_slippage(): shared trading-cost model, used by every strategy backtest
    portfolio.py        # multi-asset harness: load aligned bars, weights table -> net daily returns, summary stats
  strategy/
    aapl_sma.py            # the live, chosen version of tests/sma/sma.py's crossover for AAPL --
                            # given today's bars, what's today's position? (no backtest/optimizer code)
  trading/
    executor.py            # order sizing, marketable-limit submission (with client_order_id
                            # idempotency), fill reconciliation, and CSV trade logging
    run_daily.py            # entrypoint: risk checks -> compute signal -> rebalance -> log -> notify.
                            # runs once per trading day near market open, scheduled by
                            # .github/workflows/run_daily.yml (see "Automation" below)
    eod_summary.py           # separate entrypoint, runs once after market close: sends a daily
                             # PnL + portfolio-stats notification (eod_summary.yml)
    intraday_check.py        # separate entrypoint, runs ~hourly during market hours: the fast
                             # circuit breaker leverage needs (intraday_check.yml)
    orb/                     # the ORB leveraged-ETF strategy's scheduled jobs (see "Live Trading (ORB ...)"):
                             # common.py (orders, native trailing stops, state, risk guards),
                             # signal_and_entry.py, force_flat.py, eod_summary.py,
                             # overnight_extend.py, overnight_exit.py, macro_entry.py
  risk/
    risk_manager.py         # market-hours check, max-drawdown kill switch (persisted halt requiring
                             # manual risk_manager.clear_halt()), daily loss limit (self-clearing),
                             # flatten_position()
  dashboard/
    build_dashboard.py      # renders data/orders/trade_log.csv + live Alpaca account/portfolio
                             # data into a single static index.html (no server, no JS) --
                             # published to GitHub Pages as the last step of every workflow
  notifications/
    notifier.py             # send_notification(): push via ntfy.sh (plain HTTPS POST, no account
                             # needed). Optional -- config is read lazily, so nothing else breaks
                             # if it's left unconfigured

data/                   # tracked in git -- see .gitignore's negated patterns and the
                        # "Automation" section below for why (ephemeral GitHub Actions runners)
  orders/trade_log.csv  # append-only log of every rebalance order run_daily.py submits
  risk/halt_state.json         # present only when the max-drawdown kill switch has tripped
  risk/daily_loss_state.json   # same-day dedup so intraday_check.py doesn't re-notify hourly
  risk/eod_summary_state.json  # same-day dedup for eod_summary.py, safety net against a manual
                                # workflow_dispatch on top of the real scheduled run
  orb/                         # the ORB strategy's own state: trade_log.csv, positions.json,
                                # scan_metrics.json, halt_state.json, eod_summary_state.json

public/                 # src/dashboard/build_dashboard.py's output -- gitignored, never
                        # committed, exists only transiently on the runner before Pages upload

.github/workflows/      # run_daily.yml, eod_summary.yml, intraday_check.yml, publish_dashboard.yml -- see "Automation" below
                        # plus orb_*.yml (six ORB jobs) -- see "Live Trading (ORB ...)"

tests/                  # NOTE: this is a strategy research/prototyping area, not pytest unit tests
  bar_permute.py         # Monte Carlo permutation testing utility shared by every strategy below
  donchian/
    donchian.py            # Donchian channel breakout: core strategy, in-sample vs. walk-forward
    insample_donchian_mcpt.py    # permutation test: is the in-sample result just overfitting?
    walkforward_donchian_mcpt.py # permutation test: is the walk-forward result statistically real?
  sma/
    sma.py                 # 2-SMA crossover strategy, with annualized Sharpe ratio and profit factor
    insample_sma_mcpt.py         # permutation test for the SMA in-sample result
    walkforward_sma_mcpt.py      # permutation test for the walk-forward result
  three_sma/
    three_sma.py                 # 3-SMA variant: long only when fast > med > slow are all aligned
    insample_three_sma_mcpt.py   # permutation test for the 3-SMA in-sample result
  mean_reversion/
    mean_reversion.py            # Bollinger-Band mean reversion: core strategy, in-sample vs. walk-forward, with slippage modeled
    insample_mean_reversion_mcpt.py  # permutation test for the mean-reversion in-sample result
  volume_spike/
    volume_spike.py               # volume-spike momentum: long after an unusually large, up-close volume bar
    insample_volume_spike_mcpt.py # permutation test for the volume-spike in-sample result (volume-aware permutation)
  dual_momentum/
    dual_momentum.py              # monthly rotation into the strongest of SPY/EFA/TLT/GLD, or cash (uses src/backtest/portfolio.py)
  vol_regime/
    vol_regime.py                 # Donchian breakout gated to only fire when ATR is expanding vs. its own baseline
    insample_vol_regime_mcpt.py   # permutation test for the vol-regime in-sample result
```

See `tests/README.md` for more detail on the strategy research area and what Monte Carlo permutation testing (MCPT) is actually checking for.

## Data Sources: yfinance vs. Alpaca

`get_bars(symbol, start, end, interval=...)` in `src/data/market_data.py` is the single entry point for both data sources — it always returns the same shape (`timestamp`, `symbol`, `open`, `high`, `low`, `close`, `volume`), so strategy code never needs to know which source it's using, and **doesn't choose one**: the source is derived entirely from `interval` and `start`. The rule: **Alpaca whenever the whole requested range is covered by its IEX feed (`start >= 2020-07-27`), yfinance otherwise.** That means intraday bars always come from Alpaca (yfinance can't serve enough intraday history to be useful here anyway) or raise if `start` predates the IEX horizon, while daily-and-coarser bars (`"1d"`, `"1wk"`, `"1mo"`) go to Alpaca for any range starting on/after 2020-07-27 and fall back to yfinance only when older history is actually needed. This mapping exists because the two sources have very different limitations:

### yfinance (used when history before 2020-07-27 is needed)
- **No API key needed** — zero setup, works immediately.
- **Daily/weekly/monthly bars**: full history, often going back decades — this is the only reason it's used at all now that Alpaca handles everything from 2020-07-27 onward.
- Intraday bars are deliberately never requested from yfinance here — Yahoo only serves roughly the **last 7-8 days** for 1-minute bars and **~60 days** for 5m/15m/30m/1h, which isn't enough history for the walk-forward/MCPT testing this project does.
- Prices come back split/dividend-adjusted (`auto_adjust=True`).
- Read-only — there's no way to place trades through yfinance. It's a data source only.
- Worth knowing if this ever runs on a cloud server instead of a home connection: Yahoo occasionally rate-limits or blocks requests from datacenter IP ranges more aggressively than residential ones. Not a problem seen yet, but a real, documented risk of yfinance specifically — one more reason to prefer Alpaca whenever the date range allows it.

### Alpaca (used whenever the full requested range is on/after 2020-07-27, any interval)
- **Requires an API key/secret** (see Setup above) — free tier is enough for this project's data needs.
- Historical data here is pulled from the **IEX feed** (`feed='iex'` in `get_alpaca_bars`), which is free but has its own limitation: **no historical coverage before 2020-07-27**. Without a guard, requesting an earlier start date wouldn't fail — it would silently come back with bars starting at 2020-07-27 instead of your actual requested range (confirmed by testing: minute-bar requests going back to 2018/2020-01 silently truncate). `get_bars` raises a `ValueError` instead of allowing that silent truncation for intraday requests — see "Guardrails" below. (Daily+ requests before the horizon don't need a guard; they just route to yfinance instead.)
- Once you're inside that window, **intraday granularity is available across the full multi-year range** — 1-minute, 5-minute, 15-minute, 30-minute, hourly, all with years of history, not just a few days/months like yfinance.
- `adjustment='all'` is used, so both stock splits and dividends are adjusted for — important since a live stock split (e.g. AAPL's 4-for-1 split on 2020-08-31) would otherwise show up as a fake ~75% price crash in the raw series.
- Alpaca is also the source `src/trading/` actually places live/paper orders through — using it for data too (whenever possible) means the live trading path and its data path share one dependency instead of two.

### Guardrails

`get_bars` raises `ValueError` up front — before ever hitting the network — instead of letting either source's limitation silently corrupt a backtest:

| Situation | What happens |
|---|---|
| Intraday interval (`1m`/`5m`/`15m`/`30m`/`1h`) with `start` before 2020-07-27 | Raises immediately, naming the exact cutoff. Without this, Alpaca would silently start the series at 2020-07-27, and a strategy backtesting "2018-2024" would actually only be testing 2020-2024 with no indication anything was cut. |
| Alpaca returns zero bars for a valid request (bad symbol, market holiday range, etc.) | `get_alpaca_bars` raises `ValueError` naming the symbol/date range/interval, rather than returning an empty frame that would silently break every rolling calculation downstream. |

If you need years of intraday history *and* it must predate mid-2020, neither free source covers that — you'd need a paid data vendor, which is out of scope for this project. A request spanning both sides of 2020-07-27 (e.g. `start=2016`) is served entirely from yfinance rather than being stitched across both sources — this avoids a discontinuity in the series from two vendors' slightly different adjustment methodologies, at the cost of not using Alpaca for the recent portion of a long-history request. If you need to force a specific source for some other reason, call `get_yfinance_bars` / `get_alpaca_bars` directly instead of `get_bars`.

## The `INTERVAL` / `BAR_CONFIG` pattern

Several strategy files (see `tests/mean_reversion/mean_reversion.py` for the clearest example) define one `INTERVAL = "1m"` constant at the top of the file. Everything that's *mechanically* derived from bar frequency — Sharpe ratio annualization, walk-forward retrain cadence (`train_lookback`/`train_step`) — is looked up from `src/bar_config.py`'s `BAR_CONFIG[INTERVAL]` dict instead of being hardcoded. Flipping `INTERVAL` to `"1d"`, `"1h"`, `"5m"`, `"15m"`, or `"30m"` updates all of that automatically.

What does **not** auto-scale: things like the rolling `window` size or a strategy's parameter-sweep range (e.g. the z-score range in `mean_reversion.py`) are strategy-specific choices, not something derivable from interval alone — "20 bars" means something very different as 20 minutes vs. 20 days, so those still need to be tuned by hand whenever you change `INTERVAL`.

## Live Trading (AAPL SMA)

The first strategy graduated from `tests/sma/` into live (currently **paper**) execution. Three entrypoints, each scheduled by its own GitHub Actions workflow — see "Automation" below for how and when:

- `python -m src.trading.run_daily` — runs once per trading day at 9:45am America/Chicago. Order of operations: is the kill switch already tripped? → is the market even open? → has max drawdown breached? → has today's loss limit breached? → compute today's signal from fresh bars → size and submit a marketable-limit rebalance order if the signal implies a different position, otherwise just hold. **Always sends a notification** either way — a "BOUGHT/SOLD" message on an actual trade, or a daily check-in message ("signal long, holding N shares, no trade needed") when nothing changed, so silence never has to be interpreted as "did this even run today?"
- `python -m src.trading.eod_summary` — runs once after close, at 4:00pm America/Chicago: sends a notification with today's equity, today's PnL, **total PnL since the strategy's first trade** (not since the account was funded — see "Dashboard" below for why that distinction matters), drawdown, and position size.
- `python -m src.trading.intraday_check` — runs hourly, 10am-3pm America/Chicago. Shares `run_daily.py`'s `check_risk_limits()` (same drawdown/daily-loss checks, same flatten-and-log-and-notify behavior) but never computes a signal or opens a new position — it exists purely as a faster circuit breaker. See "Leverage" below for why this exists.

**Risk controls** (`src/risk/risk_manager.py`):
- **Max drawdown kill switch**: flattens the position and writes `data/risk/halt_state.json`, which blocks every future run until `risk_manager.clear_halt()` is called manually after reviewing what happened — deliberately does not auto-resume, since a large drawdown should get a human's attention, not just time passing.
- **Rebalance band**: while staying long, `run_daily` skips rebalances smaller than 5% of the target position (`REBALANCE_BAND_PCT`), so it doesn't trade 1-2 shares every time equity wiggles. Opening, closing and re-levering after a cut always trade. The max-drawdown check compares live account equity against the peak, not the last (a session old) daily history point.
- **Unit tests**: `pip install -r requirements-dev.txt` then `python -m pytest tests/unit` — a fake Alpaca client exercises the move limits, same-day memory, drawdown and band without any network calls.
- **Daily move limits** (measured on AAPL's own drop from yesterday's close, not on leveraged equity): down 2.5% cuts the position to 1x; down 5% flattens it. Either one holds for the rest of *that calendar day only*, then clears itself automatically the next trading day (run_daily re-levers to 2x) — a single bad day is normal variance in a way a large drawdown isn't.
- **Market-hours check**, so it never trades against stale after-hours quotes.
- Both breach checks live in `run_daily.py`'s `check_risk_limits()`, shared with `intraday_check.py` rather than duplicated — see "Leverage" below for why a second, more frequent caller of this same function exists at all.

**Notifications** (`src/notifications/notifier.py`, optional): a push via [ntfy.sh](https://ntfy.sh) (a plain HTTPS POST to a topic you pick, read via the ntfy app) fires on every `run_daily` run (always, trade or not — see above), on each of the four risk conditions, and on the end-of-day summary. `intraday_check` is the one exception that stays silent on a clean check — it runs hourly, so notifying on every "all fine" would be pure noise; it still speaks up immediately on an actual breach. Started as email-to-SMS (Gmail SMTP → a carrier's gateway address), but two different gateways (AT&T's `txt.att.net`, then a third-party alternative) both silently failed to deliver — email relay failures happen *asynchronously* (a bounce email arrives back at the sender, sometimes minutes later), so a script has no way to detect them at send time at all. ntfy's plain synchronous HTTP response fixes that: a delivery failure raises immediately, in the same process, instead of arriving as an email bounce after the script has already exited. A notification failure is always non-fatal either way — it never blocks the actual trading/risk logic (see `run_daily.py`'s `notify()` wrapper).

**Position sizing**: `TARGET_ALLOCATION_PCT` in `src/strategy/aapl_sma.py` (currently `1.0`, i.e. all-in) is a fraction of account equity rather than a fixed dollar/share amount — the same mechanism will support running several strategies off one account later by giving each a smaller slice.

**Leverage**: `LEVERAGE_MULTIPLIER` in `src/strategy/aapl_sma.py` is currently `2.0` (2x overnight Reg T margin — this strategy always holds positions across multiple days, so the *intraday* 4x day-trading buying power some accounts get is never actually applicable here, regardless of what it's set to). `executor.get_target_shares` computes the target as `equity * allocation_pct * leverage_multiplier` explicitly, rather than reading `account.buying_power`/`regt_buying_power` directly — those reflect *remaining* capacity after any existing position rather than the intended total target, and Alpaca's own `account.multiplier` can read `4` even on a small paper account (it simulates a >$25k pattern-day-trader account regardless of actual equity; a real live account this size would not get that multiplier at all). Losses scale with leverage exactly as much as gains do — this is *why* `intraday_check.py` exists: without it, a fast intraday move on a 2x position could trigger an Alpaca-forced margin-call liquidation hours before `run_daily.py`'s next scheduled check would ever see it. `MAX_DRAWDOWN_PCT`/`MAX_DAILY_LOSS_PCT` stay valid as equity-percentage limits regardless of leverage, but a levered position hits them faster for the same underlying price move. Margin interest on the borrowed portion is also a real, ongoing cost that isn't modeled anywhere in `apply_slippage` or the backtests.

**A known simplification worth knowing about**: only whole shares are traded (no fractional/`notional` orders), and price/equity are rechecked live on every run, so the exact share count bought/sold can vary slightly day to day even when nothing strategic changed — this is why `run_daily.py` explicitly skips trading when the signal hasn't actually flipped, rather than re-sizing to a fresh target every run.

## Live Trading (ORB leveraged-ETF strategy)

Strategy designed with Greg Draughn (github.com/gregfdraughn), originally in his LeveragedETFOrb repo.

The second live strategy (also **paper**). It's an intraday **Opening Range Breakout** across four sectors, always *long* a 3x ETF: the bull wrapper on an upside breakout, the bear wrapper on a downside one (QQQ -> TQQQ/SQQQ, XLK -> TECL/TECS, XLF -> FAS/FAZ, SOXX -> SOXL/SOXS). The signal rules live in `src/strategy/orb.py` (shared with the backtest in `tests/orb/`, so what trades live is exactly what gets tested); the scheduled jobs live in `src/trading/orb/`.

**The rule**: the opening range is the first 30 minutes (08:30-09:00 CT). A sector fires when its price is outside that range *and* on the same side of VWAP, *and* its opening-range volume is at least 2x its 20-session average (RVOL). If several fire, the highest RVOL wins. One position at a time, sized at 25% of equity in whole shares (about $2,500, i.e. 18-72 shares at current prices on the $10k account).

**Its own Alpaca account.** ORB trades a separate $10k paper account (`ORB_ALPACA_API_KEY` / `ORB_ALPACA_API_SECRET`). Sharing the SMA account would mix buying power (SMA already uses all of it at 2x), let one account-wide drawdown kill switch halt both bots, and blend both into one Sharpe ratio on the dashboard. Market data still uses the main `ALPACA_API_KEY`.

**Jobs** (America/Chicago; the market is open 08:30-15:00 CT):

| CT | Job | What it does |
|---|---|---|
| 08:45 | `python -m src.trading.orb.overnight_exit` | sell everything held overnight (`orb-ext`, `orb-macro`) |
| 09:30, 10:30, 11:30, 12:30 | `python -m src.trading.orb.signal_and_entry` | if flat: scan the four sectors, buy the winner, place a 2% trailing stop |
| 13:45 | `python -m src.trading.orb.overnight_extend` | an `orb` position up >= 1.5% is kept overnight: trail widened to 5%, re-tagged `orb-ext` |
| 14:30 | `python -m src.trading.orb.force_flat` | sell every intraday position (30 min before the close) |
| 14:45 | `python -m src.trading.orb.macro_entry` | the session before NFP/FOMC/CPI: buy TQQQ or SQQQ to hold overnight (`orb-macro`) |
| 15:15 | `python -m src.trading.orb.eod_summary` | equity, day/total PnL, drawdown, what's held overnight (once per day) |

**Scheduling** works exactly like the SMA bot's (see "Automation" below): each job has a `workflow_dispatch`-only workflow, called by a cron-job.org entry set to **America/Chicago**, weekdays only. After the job, the workflow commits `data/orb/` back and republishes the dashboard through the shared `publish_dashboard.yml`. Each has its own concurrency group, so ORB jobs never queue behind the SMA bot's.

| cron-job.org (America/Chicago, Mon-Fri) | Workflow | Concurrency group |
|---|---|---|
| 08:45 | `orb_overnight_exit.yml` | `orb-overnight-exit` |
| 09:30, 10:30, 11:30, 12:30 (four entries) | `orb_signal_and_entry.yml` | `orb-entry` |
| 13:45 | `orb_overnight_extend.yml` | `orb-overnight-extend` |
| 14:30 | `orb_force_flat.yml` | `orb-force-flat` |
| 14:45 | `orb_macro_entry.yml` | `orb-macro-entry` |
| 15:15 | `orb_eod_summary.yml` | `orb-eod-summary` |

**Secrets** to add in the repo settings (Settings -> Secrets and variables -> Actions): `ORB_ALPACA_API_KEY`, `ORB_ALPACA_API_SECRET` (the ORB paper account) and `NTFY_TOPIC_ORB`. The existing `ALPACA_API_KEY` / `ALPACA_API_SECRET` are still used for market data.

Every job starts the same way (`common.preflight()`): reconcile state with the broker, stop if halted, stop if the market is closed (logged as `market_closed`).

**Overnight legs:**
- **`orb-ext` (extension).** At 13:45 CT an intraday position already up at least 1.5% isn't force-flattened: its native stop is replaced with a 5% trail (2% would be knocked out by an ordinary overnight gap) and it's sold at 08:45 CT next session. In the trade log the buy stays under `orb` (it was logged at entry), the extension is a no-order `extended_overnight` row under `orb-ext`, and the sell is under `orb-ext`; a round trip whose sell is `orb-ext` counts toward the `orb-ext` leg.
- **`orb-macro` (macro carry).** At 14:45 CT, if the next trading session has a high-impact release (`src/data/economic_calendar.py`), buy TQQQ when QQQ is above its 20-day SMA or SQQQ when below, 25% of equity on a 5% trail, sold at 08:45 CT. It skips if that ETF is already held, sizes down so extension + macro never exceed 50% of equity, and skips early-close days.
- Alpaca trailing stops only trigger in regular hours, so overnight the 5% stop protects from the 08:30 CT open, not against the gap itself.
- **Macro calendar upkeep.** The release dates are hardcoded (no API key, nothing to break before the open). They must be extended each year from the BLS and Fed schedules linked in that file; within 30 days of the last date, `macro_entry` sends a once-a-day reminder, and past it the macro leg simply stops trading.

**Risk controls:**
- **Native trailing stop.** The 2% stop is an Alpaca `trailing_stop` order (GTC), not something the bot polls: Alpaca ratchets it up with the price and sells for us between runs. Two consequences: a resting stop *holds* the shares, so every exit cancels the stop first (and waits for the cancel to be confirmed) or the sell is rejected; and because the stop can sell without us, every job first checks `positions.json` against the broker -- a position that's gone means the stop fired, so its fill is logged and the position forgotten. After a stop-out a later scan the same day may re-enter (each buy's `client_order_id` includes the time, so it isn't rejected as a duplicate).
- **Max drawdown kill switch (15%)**, checked before every entry: flattens everything and writes `data/orb/halt_state.json` -- the ORB bot's own file, so it never halts the SMA bot (or vice versa). Clear it by hand after reviewing:
  `python -c "from src.risk import risk_manager as rm; from src.trading.orb.common import HALT_PATH; rm.clear_halt(HALT_PATH)"`
- **Early-close guard.** On early-close days (e.g. 12:00 CT on Christmas Eve) the 14:30 force-flat would run after the bell. So any trading job that runs within 45 minutes of Alpaca's reported close flattens everything instead of doing its normal job.
- **Partial fills**: a buy that doesn't fully fill within a minute has its remainder canceled; the stop and state use the shares actually bought.

**State files** (`data/orb/`, committed back by the workflows like the SMA bot's):
- `trade_log.csv` -- same columns as `data/orders/trade_log.csv`; the `strategy` column is the leg (`orb`, `orb-ext`, `orb-macro`). Exits are logged as filled `sell` rows, so realized P&L per leg comes from pairing buys with sells. Rows with no order (`no_signal`, `market_closed`, `halted`, `force_flat`, `max_drawdown_breach_x%`, ...) only record why nothing traded.
- `positions.json` -- open positions by symbol: leg, qty, entry price/time, the stop's order id, trail %, and whether it's held overnight. `{}` when flat.
- `scan_metrics.json` -- the last 60 scans, every sector's RVOL/range/VWAP, for the dashboard.
- `halt_state.json` (only when halted) and `eod_summary_state.json` (same-day dedup).

**Notifications** go to their own ntfy topic, `NTFY_TOPIC_ORB`, prefixed `ORB bot:`.

**Tests**: `python -m pytest tests/unit` -- `tests/unit/test_orb_live.py` runs every job against a fake Alpaca client (sizing, stop placement, cancel-before-sell, stop-out reconcile, re-entry, early close, drawdown halt, extension, overnight exit, macro sizing and skips).

## Automation (GitHub Actions)

Three workflows in `.github/workflows/` (`run_daily.yml`, `eod_summary.yml`, `intraday_check.yml`) run the three entrypoints above (each then calls `publish_dashboard.yml`), each started via `workflow_dispatch` (by cron-job.org, or by hand). Requires three repo secrets: `ALPACA_API_KEY`, `ALPACA_API_SECRET`, `NTFY_TOPIC`.

**Scheduling**: the workflows have no `cron:` of their own. GitHub's `schedule:` trigger is best-effort and UTC-only: logged `run_daily` runs landed 3-7 hours after target and about 29% found the market already closed. Instead, [cron-job.org](https://cron-job.org) calls each workflow's `workflow_dispatch` endpoint (a fine-grained token limited to this repo with Actions write) at the right America/Chicago time, so DST is handled on its side. Targets: `run_daily` 9:45am, `intraday_check` hourly 10am-3pm, `eod_summary` 4:00pm. The same-day order ID (`AAPL-sma-<date>`) and `eod_summary`'s dedup guard protect against a duplicate dispatch.

**Concurrency groups are per-repo, not per-workflow**: all three workflows initially shared the literal `concurrency: group: "pages"`, copied from GitHub's official single-workflow Pages template without realizing concurrency groups are shared *repo-wide* across every workflow file using the same name, not scoped to the file that declares it. With `cancel-in-progress: false`, GitHub keeps only one additional run queued per group and drops older superseded ones — so all three workflows were needlessly serialized against each other, silently dropping most of `intraday_check`'s hourly triggers and cascading multi-hour delays into the other two. Each workflow now has its own distinct group (`run-daily-pages`, `eod-summary-pages`, `intraday-check-pages`).

**Ephemeral-runner state persistence**: every scheduled run starts from a fresh `git checkout` — nothing written to disk (the trade log, halt state) would survive to the next run otherwise. Each workflow's last step commits `data/orders/trade_log.csv` and anything under `data/risk/` back to the repo (`git diff --cached --quiet` guards against an empty commit when nothing changed). This required un-ignoring those specific files in `.gitignore`, which still ignores every other CSV/JSON by default. Getting this right surfaced a real, previously-invisible bug: `.gitignore` does **not** support trailing inline comments — a `#` anywhere but the start of a line is read as a literal part of the pattern, not a comment. `data/risk/*.json  # some comment` and `*.csv  # some comment` had silently matched nothing since the day they were written, meaning those ignore rules had never actually been active (harmless by luck, since the only files that ever landed there were the ones meant to be tracked anyway — but any stray CSV or JSON would have been trackable too, which was never the intent). Fixed by moving every comment onto its own line.

**Same-day duplicate-notification guards**: two small state files, both self-clearing by design (checked against `dt.date.today()`, so a new day naturally invalidates them with no cleanup needed) — `eod_summary_state.json` (above) and `data/risk/daily_loss_state.json`, which stops `intraday_check.py` from re-flattening (harmlessly) and re-notifying every single hourly check on a day where the daily-loss limit stays breached. The max-drawdown breach doesn't need an equivalent, since its halt already persists via `risk_manager.is_halted()`.

## Dashboard (GitHub Pages)

`src/dashboard/build_dashboard.py` renders a single static `index.html` (styled to match jameslaprocido.com, no JavaScript — the only external asset is the Google Fonts stylesheet; the equity curve is inline SVG) from `data/orders/trade_log.csv` plus Alpaca's live account/portfolio-history endpoints: current equity, today's PnL, **total PnL**, drawdown from peak, annualized Sharpe ratio, position size, a halted-status banner when relevant, an equity chart (with auto-scaled `$`/date axes) comparing the strategy against a live AAPL buy-and-hold benchmark, and a recent-activity table. No database — the CSV and Alpaca's own API are the only sources of truth, matching the rest of this system's design.

**The chart/Total-PnL/Sharpe window starts at the strategy's first trade, not the account's funding date** — `executor.find_strategy_start_date()` reads the trade log for the earliest `filled` order and uses that as the boundary, trimming `risk_manager.get_real_equity_history()`'s output (which itself already strips Alpaca's own padding: every day before the account had *any* activity comes back as a literal `0.0`, not `None`) to start there. This matters because an account can sit funded-but-flat for weeks before the strategy's first real trade — counting that idle stretch as part of "the strategy's performance" would understate a real edge (all those zero-return days dilute Sharpe) and make the buy-and-hold comparison meaningless (the benchmark would show whatever AAPL did while the bot was doing literally nothing). The window is fully dynamic — it's whatever the trade log says today, not a hardcoded range — and both series (strategy and benchmark) always use the identical window so they stay directly comparable.

It's a **build step, not a server**: `.github/workflows/publish_dashboard.yml` builds the page and deploys it via `actions/upload-pages-artifact` + `actions/deploy-pages`. Each of the three trading workflows (`run_daily`, `eod_summary`, `intraday_check`) calls it as a final job (`workflow_call`), so the page refreshes on whatever cadence the workflow that happened to run last dictates; it can also be run by hand (`workflow_dispatch`) to refresh without trading. It checks out `main` rather than the triggering commit, so it renders the trade log / risk state the trading job just committed. Build and deploy are separate jobs, and the deploy retries once after 30s: `deploy-pages` used to fail on about 1 in 4 runs with "Found 0 artifact(s)" even though the upload had just finalized (GitHub's artifact listing lagging the upload). Deploys share one repo-wide concurrency group (`pages-deploy`) so an older pending deploy is dropped in favor of the newest; the trading jobs themselves keep their own separate groups. The generated `public/` directory is never committed to the repo (gitignored) -- it only exists transiently on the runner between generation and upload.

**The ORB strategy has its own page at `/orb/`** (`src/dashboard/build_orb_dashboard.py`, built by the same workflow right after the SMA page, so one Pages deploy ships both; a small "Strategies: SMA · ORB" row links them). It uses the SMA page's stylesheet and the same `.stat` labels, reads the ORB paper account (`ORB_ALPACA_API_KEY` / `ORB_ALPACA_API_SECRET`) and the state files in `data/orb/`, and shows: equity vs. QQQ buy-and-hold from the first ORB fill, realized **P&L by leg** (`orb`, `orb-ext`, `orb-macro` -- buy and sell fills are paired per symbol; a trade sold under `orb-ext` counts entirely toward the extension leg even though it was bought under `orb`; open positions aren't counted), the latest **sector scan** (each sector's RVOL against the 2.0x threshold and which one was traded, plus recent scans), the **backtest & statistical test** results from `data/orb/backtest_results.json` (per-leg and walk-forward metrics, in-sample and walk-forward permutation-test p-values; p < 0.05 = passed), open positions, recent activity, and a warning when the hardcoded macro calendar is within 30 days of running out. It also copies `backtest_results.json` to `public/orb/backtest.json`, which jameslaprocido.com reads for the strategy's test status. **It never fails the publish:** with no ORB keys it renders a "Not live yet" page (stats `N/A`, backtest card still shown), and any other error prints a traceback, writes a fallback page and exits 0 -- the SMA page must always deploy.

**One manual step required** (can't be done via a file change): in the repo's Settings → Pages, set **Source** to **"GitHub Actions"** (not the older branch-based option) — this is what makes the `actions/deploy-pages` step have somewhere to publish to. After that, the workflows handle everything else.

## Next Steps

Scheduling is solved (see "Automation"). A VM was written and then dropped as unnecessary. Revisit only if intraday strategies need tighter timing.

One thing to watch if research/backtest scripts ever run at scale on a VM: yfinance is occasionally rate-limited from datacenter IP ranges (see "Data Sources" above). Not expected to matter for the live AAPL SMA path itself, since its daily data pull already routes through Alpaca.

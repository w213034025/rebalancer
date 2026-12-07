# Top-5 Mega-Cap Rebalancing Engine (Educational)

> **This is educational software, not financial, investment, or trading
> advice.** Automated trading carries real risk of capital loss from bugs,
> slippage, bad data, regime shifts, transaction costs, and events no
> backtest captures. Run on a **paper trading account only**. Past
> optimization results do not predict future returns. If this bot will ever
> manage money on behalf of someone else, registration/compliance
> requirements apply in most jurisdictions — that is a legal question for a
> licensed professional, not something this code addresses.

## Quick start (install, run, test)

Requires **Python 3.10+** and git. No API keys are needed for the dashboard or the tests.

```bash
git clone https://github.com/w213034025/rebalancer.git
cd rebalancer
./run.sh                 # creates .venv, installs requirements, opens the dashboard at http://localhost:8501
./run.sh test            # 26 offline tests (no network, no keys, no broker); expect "26 passed"
./run.sh test --demo     # same tests with plain-English narration of what each one proves
./run.sh check           # dry-run rebalance cycle (needs network; keys only for broker positions)
./run.sh backtest        # backtest + experimental ML comparison (needs network)
```

On Windows without bash, use: `python -m venv .venv`, activate it, `pip install -r requirements.txt`,
then `streamlit run dashboard.py` or `python -m pytest -q`.

The **dashboard** (`dashboard.py` + `dashboard_logic.py`) is simulation-only: it never imports
`broker_alpaca.py`. Its default **Offline demo** mode uses generated prices and works with no network;
**Yahoo Finance** mode uses live data. Saved runs go to the same SQLite file as the engine's audit log
(`logs/rebalancer.sqlite3`). Dashboard pages: Overview & Rebalance, Backtest Replay, Backtest & Model,
Run History, About & Methodology.

**Tests** live in `tests/` (unit, integration, full-cycle system test with a stubbed broker). They prove the
code's logic on seeded fake data; they do not prove the strategy is profitable.

See `DEMO.md` for the demo script and `USER_GUIDE.md` for a plain-language walkthrough.

## What this is

A systematic allocation + rebalancing engine for a fixed 5-stock universe
(NVDA, AAPL, GOOGL, MSFT, AMZN as of late Aug 2026). It periodically:

1. Pulls recent price history.
2. Computes long-only, capped mean-variance ("Modern Portfolio Theory")
   target weights (max Sharpe by default) via PyPortfolioOpt.
3. Compares target weights to actual current holdings (read from the
   broker, never assumed).
4. Rebalances only when drift exceeds a threshold, on a weekly/monthly
   calendar, or both ("hybrid" mode).
5. Sizes and submits marketable-limit orders through Alpaca's paper API.

It is **not** a day-trading or high-frequency system — the fastest cadence
is a daily drift check, and the actual trading cadence is expected to be
weekly-to-monthly.

## Project layout

```
config.py              All tunable parameters (universe, caps, thresholds, costs)
data_feed.py           yfinance price retrieval + validation
features.py            Feature engineering for the experimental forecaster
forecaster.py          Experimental pooled ridge/LightGBM return forecaster (gated, NOT used live)
optimizer.py           PyPortfolioOpt max-Sharpe optimization + cash buffer
portfolio_state.py     Current weights, drift calc, trade sizing, out-of-universe handling
broker_alpaca.py       Alpaca paper-trading adapter (dry-run by default)
rebalance_engine.py    Orchestrates one full cycle, logs to SQLite
scheduler.py           APScheduler process for calendar/threshold cadence
backtest.py            Historical backtest vs equal-weight benchmark (+ drift_reference switch)
robustness_check.py    Multi-window robustness check; --drift-policy compares backtest vs live policy
dashboard.py           Streamlit app (5 pages)
dashboard_logic.py     Dashboard calculations, offline data, run history
main.py                CLI entry point
tests/                 26 offline tests (unit, integration, system)
run.sh                 One-command runner
```

## Paper trading setup (optional, CLI only)

Create a **paper trading** account at https://alpaca.markets, then copy `.env.example` to `.env` and fill in:

```bash
ALPACA_API_KEY=your_paper_key
ALPACA_SECRET_KEY=your_paper_secret
ALPACA_PAPER=true   # keep this true
```

## Usage

```bash
# Dry run — computes everything, logs it, submits NO orders
python main.py check

# Force a rebalance regardless of drift (still dry-run by default)
python main.py check --force

# Actually submit orders to your PAPER account
python main.py check --live

# Historical backtest vs. an equal-weight benchmark
python main.py backtest

# Long-running process that checks drift daily and rebalances on the
# configured calendar/threshold policy
python main.py schedule
```

Every cycle is logged to `logs/rebalancer.sqlite3` (target weights, actual
weights, computed drift, trades attempted, whether they executed) so you
can audit exactly what the optimizer decided and why, after the fact.

## Before you even think about going live

- [ ] Run in dry-run and paper mode for at least several weeks across
      different market conditions.
- [ ] Review every logged cycle — does the optimizer's behavior make sense?
- [ ] Stress-test with bad/missing data (`data_feed.py` raises rather than
      silently guessing, but confirm your alerting actually reaches you).
- [ ] Understand and accept the tax and cost implications of your actual
      rebalancing frequency.
- [ ] If any third party's money is involved, talk to a securities
      attorney before doing anything else.
- [ ] Replace the free yfinance feed with a paid, SLA-backed data source
      if you plan to run this unattended.

## Key parameters to sanity-check (config.py)

| Parameter | Default | Notes |
|---|---|---|
| `MAX_WEIGHT` | 0.40 | Single-name cap |
| `LOOKBACK_DAYS` | 756 (~3y) | Mean/covariance estimation window |
| `DRIFT_THRESHOLD` | 0.04 | Absolute weight drift that triggers a trade |
| `CASH_BUFFER` | 0.07 | Always-uninvested cushion |
| `EST_SLIPPAGE_BPS` | 5.0 | Assumed slippage for sizing/backtest costs |

## Known simplifications / things to harden before relying on this

- `yfinance` is free but unofficial and rate-limited; swap in Polygon,
  Tiingo, or Alpaca market data for production reliability.
- Sample mean historical returns (the optimizer's default expected-return
  estimator) are notoriously noisy over short windows — consider CAPM-based
  or shrinkage expected-return estimators for a 5-asset universe.
- Backtest vs live drift policy: the backtest measures drift against the last
  traded target (`drift_reference="last_traded"`); the live engine re-optimizes
  each cycle and measures against that fresh target, so it can trade more often.
  Run `python robustness_check.py --drift-policy` (needs live data) to measure the gap.
- Holdings outside `TICKERS` are ignored with a warning by default; set
  `LIQUIDATE_OUT_OF_UNIVERSE=true` to sell them (dedicated accounts only).
- A rejected order halts the remaining orders in that cycle; the failure is
  recorded in the audit log's trades JSON and the dashboard marks it PARTIAL.
- The backtest is a simplified daily-close model; it doesn't model
  intraday liquidity, partial fills, or borrowing costs.
- No corporate-action handling beyond what `yfinance`'s adjusted close
  already accounts for — verify around large splits/spinoffs.
- Universe is hardcoded; add a periodic market-cap-ranking check if you
  want it to track "current top 5" automatically.

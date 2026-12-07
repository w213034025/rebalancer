# User Guide — Top-5 Mega-Cap Rebalancing Engine

*Educational software, not financial advice. It never trades unless you explicitly enable paper trading.*

## 1. What it does
You hold NVDA, AAPL, GOOGL, MSFT and AMZN. Over time prices move and your mix drifts away from a sensible target.
This tool computes a target mix (max-Sharpe, each stock 5–40%, 7% kept in cash), measures how far you have drifted, and
tells you which trades would bring you back — only when the drift is large enough (4 points) to be worth the cost.

## 2. Install and start
```bash
git clone https://github.com/w213034025/rebalancer.git
cd rebalancer
./run.sh
```
Your browser opens the dashboard at http://localhost:8501. No accounts or keys are needed.
Run `./run.sh test` to confirm everything works (expect "26 passed").

## 3. Using the dashboard (left sidebar)
| Page | What to do | How to read it |
|---|---|---|
| **Overview & Rebalance** | Choose *Offline demo* (generated prices) or *Yahoo Finance* (live). Enter your holdings as percentages and a portfolio value; press the run button. | Bars compare *current* vs *target* weights. The drift table shows each stock's gap. If the biggest gap is under 4 points the verdict is "no rebalance"; otherwise you get a simulated order list. |
| **Backtest Replay** | Pick a start date and Week or Month steps; press **Next** to advance, **Stop**/**Reset** to pause or restart. | Watch the strategy line vs the equal-weight line build up day by day; markers show when the engine actually traded. |
| **Backtest & Model** | Open to see the full-history comparison. | Shows the six-window robustness table and the forecaster's validation gate: the ML model **failed** the gate, so it is not used for recommendations. |
| **Run History** | Save runs from the Overview page; review them here. | Each row is a past run; the Mode column shows dry-run, executed, or PARTIAL (an order failed). |
| **About & Methodology** | Read. | Module list, security practices, and limitations. |

## 4. Command line (optional)
| Command | Purpose |
|---|---|
| `./run.sh check` | Dry-run cycle on live prices; computes everything, submits nothing. |
| `./run.sh backtest` | Full backtest with the experimental ML comparison. |
| `./run.sh test --demo` | Tests with plain-English narration. |
| `python main.py check --live` | Submits orders to an Alpaca **paper** account (needs keys in `.env`). |

## 5. Paper trading (optional)
Copy `.env.example` to `.env`, add your Alpaca **paper** keys and keep `ALPACA_PAPER=true`.
Every cycle is logged to `logs/rebalancer.sqlite3`.

## 6. Safety behaviors worth knowing
- Dry-run is the default; nothing is sent without `--live`.
- If an order is rejected mid-batch the remaining orders are halted and the failure is recorded (shown as PARTIAL).
- Stocks in your account that are outside the five-stock universe are ignored with a warning, never sold, unless you set
  `LIQUIDATE_OUT_OF_UNIVERSE=true`.
- Missing or invalid prices stop the run instead of trading blind.

## 7. Known limitations
Offline prices are synthetic. The backtest is a simplified daily-close model, and it measures drift against the last traded
target whereas the live engine re-optimizes each cycle (see README). Results are directional, not predictions.

## 8. Troubleshooting
| Symptom | Fix |
|---|---|
| `./run.sh: permission denied` | `chmod +x run.sh` |
| Yahoo Finance mode shows an error | Rate-limited or offline: switch to Offline demo and retry later. |
| Port 8501 busy | `./run.sh` again after closing the old dashboard, or `streamlit run dashboard.py --server.port 8502` |

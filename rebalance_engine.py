"""
Orchestration layer: fetch data -> optimize -> compare to current holdings
-> decide whether to trade -> size trades -> submit (or log, in dry-run).

Run this directly for a one-off check, or point scheduler.py at
`run_rebalance_cycle` for calendar/hybrid cadences.
"""
from __future__ import annotations
import json
import logging
import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path

import config
from data_feed import get_price_history, get_latest_prices
from optimizer import compute_target_weights, apply_cash_buffer
from portfolio_state import (compute_current_weights, compute_drift, needs_rebalance,
                             build_trade_list, split_universe)
from broker_alpaca import AlpacaBroker

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def _json_default(obj):
    """Fallback serializer for the audit log. Broker responses and numpy
    values contain types json.dumps rejects (uuid.UUID order IDs were the
    original bug). Audit logging must never raise after orders have already
    gone out, so anything unrecognized degrades to str() instead of crashing.
    """
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if hasattr(obj, "item"):  # numpy scalars (np.int64, np.float32, ...)
        try:
            return obj.item()
        except Exception:
            pass
    return str(obj)  # uuid.UUID and anything else


def _dumps(value) -> str:
    return json.dumps(value, default=_json_default)


def _log_to_db(record: dict) -> None:
    Path(config.LOG_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.LOG_DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rebalance_events (
            ts TEXT, target_weights TEXT, current_weights TEXT,
            drift TEXT, trades TEXT, executed INTEGER
        )
    """)
    conn.execute(
        "INSERT INTO rebalance_events VALUES (?,?,?,?,?,?)",
        (
            record["ts"],
            _dumps(record["target_weights"]),
            _dumps(record["current_weights"]),
            _dumps(record["drift"]),
            _dumps(record["trades"]),
            int(record["executed"]),
        ),
    )
    conn.commit()
    conn.close()


def run_rebalance_cycle(dry_run: bool = True, force: bool = False) -> dict:
    """
    One full cycle. Returns a summary dict (also persisted to sqlite).
    dry_run=True: compute and log everything, submit no orders.
    force=True: skip the drift-threshold gate and rebalance regardless
                (used for calendar mode, or manual runs).
    """
    logger.info("Starting rebalance cycle (dry_run=%s, force=%s)", dry_run, force)

    prices_hist = get_price_history(config.TICKERS, config.LOOKBACK_DAYS)
    raw_weights = compute_target_weights(
        prices_hist,
        min_weight=config.MIN_WEIGHT,
        max_weight=config.MAX_WEIGHT,
        risk_free_rate=config.RISK_FREE_RATE,
        objective=config.OPTIMIZATION_OBJECTIVE,
        target_return=config.TARGET_RETURN,
    )
    target_weights = apply_cash_buffer(raw_weights, config.CASH_BUFFER)

    broker = AlpacaBroker()
    positions = broker.get_positions()
    cash = broker.get_cash()
    positions, out_of_universe = split_universe(positions, config.TICKERS, config.LIQUIDATE_OUT_OF_UNIVERSE)
    if out_of_universe:
        names = ", ".join(f"{p.ticker} (${p.market_value:,.0f})" for p in out_of_universe)
        if config.LIQUIDATE_OUT_OF_UNIVERSE:
            logger.warning("Holdings outside the universe will be SOLD (LIQUIDATE_OUT_OF_UNIVERSE=true): %s", names)
        else:
            logger.warning("Ignoring holdings outside the universe (nothing will be sold; set "
                           "LIQUIDATE_OUT_OF_UNIVERSE=true to sell them): %s", names)
    current_weights = compute_current_weights(positions, cash)

    drift = compute_drift(current_weights, target_weights)
    should_trade = force or needs_rebalance(drift, config.DRIFT_THRESHOLD)

    trades = []
    executed = False
    if should_trade:
        latest_prices = get_latest_prices(config.TICKERS)
        trade_instructions = build_trade_list(positions, cash, target_weights, latest_prices)
        if trade_instructions:
            results = broker.submit_trades(trade_instructions, dry_run=dry_run)
            trades = [r for r in results]
            sent = [r for r in trades if r.get("order_id")]
            failed = [r for r in trades if r.get("failed")]
            # "executed" means at least one real order reached the broker, even if a later one failed.
            executed = (not dry_run) and bool(sent)
            if failed:
                logger.error("PARTIAL EXECUTION: %d order(s) sent, %d failed (%s). Check the broker account "
                             "and the audit log before the next cycle.", len(sent), len(failed),
                             failed[0].get("error"))
        else:
            logger.info("Drift exceeded threshold but all deltas were below MIN_TRADE_NOTIONAL.")
    else:
        logger.info("Drift within threshold (%.2f%%) — no trade this cycle.", config.DRIFT_THRESHOLD * 100)

    summary = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "target_weights": target_weights,
        "current_weights": current_weights,
        "drift": drift,
        "trades": trades,
        "executed": executed,
    }
    _log_to_db(summary)
    logger.info("Cycle complete. executed=%s trades=%d", executed, len(trades))
    return summary


if __name__ == "__main__":
    # Safe default: dry run, threshold-gated. Change flags explicitly to go live.
    run_rebalance_cycle(dry_run=True, force=False)

"""System tests: whole flow, stubbed network and broker."""
import json
import sqlite3
import sys

import pytest

import config
import rebalance_engine as eng
from broker_alpaca import AlpacaBroker
from tests.conftest import FakeClient, make_prices, narrate


def _stub_world(monkeypatch, client):
    prices = make_prices()
    monkeypatch.setattr(eng, "get_price_history", lambda t, n, end_date=None: prices[t].tail(n))
    last = prices.iloc[-1].to_dict()
    monkeypatch.setattr(eng, "get_latest_prices", lambda t: {k: last[k] for k in t})

    def fake_broker():
        b = AlpacaBroker.__new__(AlpacaBroker)      # skip key check / real client
        b.client = client
        return b
    monkeypatch.setattr(eng, "AlpacaBroker", fake_broker)


def _rows(db):
    with sqlite3.connect(db) as c:
        return c.execute("SELECT trades, executed FROM rebalance_events").fetchall()


def test_full_cycle_dry_run_submits_nothing(monkeypatch, tmp_db):
    """What: Runs the whole engine on fake prices and a fake broker, starting from 100% cash, in dry-run mode.
    Why: The most important safety property: the system can decide to trade, build orders and log everything while sending zero orders to the broker.
    """
    client = FakeClient(cash=10_000.0)               # 100% cash -> big drift -> trades
    _stub_world(monkeypatch, client)
    out = eng.run_rebalance_cycle(dry_run=True)
    tw = {k: f"{v:.1%}" for k, v in out["target_weights"].items()}
    narrate(f"Account is 100% cash. Optimizer targets: {tw}")
    narrate(f"Max drift {max(abs(v) for k, v in out['drift'].items() if k != 'CASH'):.1%} "
            f"vs {config.DRIFT_THRESHOLD:.0%} threshold -> rebalance triggered, {len(out['trades'])} orders built")
    assert out["executed"] is False
    assert len(out["trades"]) == len(config.TICKERS)
    assert client.orders == []                       # nothing sent to the broker
    narrate(f"DRY RUN: orders sent to broker = {len(client.orders)}")
    rows = _rows(tmp_db)
    narrate(f"Audit log rows written = {len(rows)}")
    assert len(rows) == 1 and rows[0][1] == 0


def test_full_cycle_live_path_logs_uuid_order_ids(monkeypatch, tmp_db):
    """What: Runs the full cycle in live mode against a fake broker whose order ids are UUID objects, like Alpaca's.
    Why: Regression test for a real bug: real Alpaca ids crashed the audit log. This proves they now save as text.
    """
    client = FakeClient(cash=10_000.0)
    _stub_world(monkeypatch, client)
    out = eng.run_rebalance_cycle(dry_run=False)      # stub client, so still no real order
    narrate(f"Live path against a FAKE broker: {len(client.orders)} orders accepted (no network involved)")
    assert out["executed"] is True and len(client.orders) == len(config.TICKERS)
    trades = json.loads(_rows(tmp_db)[0][0])
    narrate("Broker returned UUID order ids; audit log stored them as text (earlier bug, now fixed)")
    assert all(isinstance(t["order_id"], str) for t in trades)   # UUID bug regression


def test_no_trade_when_already_on_target(monkeypatch, tmp_db):
    """What: Starts the account exactly at the engine's own target weights and runs another cycle.
    Why: The engine should do nothing when nothing needs doing. Unneeded trades cost money and are a sign the drift rule is broken.
    """
    client = FakeClient(cash=10_000.0)
    _stub_world(monkeypatch, client)
    first = eng.run_rebalance_cycle(dry_run=True)
    positions = [type("P", (), {"symbol": t, "qty": "1",
                                "market_value": str(first["target"] if False else w * 10_000.0)})()
                 for t, w in first["target_weights"].items() if t != "CASH"]
    client2 = FakeClient(positions=positions, cash=first["target_weights"]["CASH"] * 10_000.0)
    _stub_world(monkeypatch, client2)
    second = eng.run_rebalance_cycle(dry_run=True)
    narrate("Holdings already at target -> drift under threshold -> no trades, no orders")
    assert second["trades"] == [] and client2.orders == []


def test_dashboard_smoke(tmp_db):
    """What: Loads the Streamlit dashboard without a browser, clicks Calculate, and visits each remaining page.
    Why: A broken page is the easiest thing to ship by accident. This catches crashes on every screen in seconds.
    """
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard.py")
    at = AppTest.from_file(path, default_timeout=60).run()
    assert not at.exception
    at.button[0].click().run()
    assert not at.exception
    narrate("Dashboard loaded headlessly and Calculate clicked without errors")
    for page in ["Backtest & Model", "Run History", "About & Methodology"]:
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, page


def test_replay_page_steps_forward(tmp_db):
    """What: Drives the Backtest Replay page: Next week, switch to Month, Next month, then Reset, checking the date cursor each time.
    Why: Confirms the controls do what the buttons say: a week is 5 trading days, a month is 21, and Reset returns to the start.
    """
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard.py")
    at = AppTest.from_file(path, default_timeout=120).run()
    at.sidebar.radio[0].set_value("Backtest Replay").run()
    assert not at.exception
    assert at.session_state["cursor"] == 0
    [b for b in at.button if b.label.startswith("Next")][0].click().run()
    assert not at.exception and at.session_state["cursor"] == 5      # one week = 5 trading days
    [r for r in at.radio if r.label == "Step"][0].set_value("Month").run()
    [b for b in at.button if b.label.startswith("Next")][0].click().run()
    assert at.session_state["cursor"] == 26                          # +21
    [b for b in at.button if b.label.startswith("Reset")][0].click().run()
    assert at.session_state["cursor"] == 0
    narrate("Replay page: Next week = +5 trading days, Next month = +21, Reset returns to the start")


def test_partial_failure_is_audited_and_halts(monkeypatch, tmp_db, caplog):
    """What: Makes the broker reject order 3 of 5, then runs a live cycle.
    Why: Regression test for a real risk: orders 1-2 were already at the broker but the error skipped the audit log. Now the sent orders and the failure are recorded, and no further orders go out.
    """
    client = FakeClient(cash=10_000.0, fail_on=3)
    _stub_world(monkeypatch, client)
    out = eng.run_rebalance_cycle(dry_run=False)
    assert len(client.orders) == 2 and client.attempts == 3          # 4th and 5th never attempted
    sent = [t for t in out["trades"] if t.get("order_id")]
    failed = [t for t in out["trades"] if t.get("failed")]
    assert len(sent) == 2 and len(failed) == 1 and "insufficient" in failed[0]["error"]
    rows = _rows(tmp_db)
    assert len(rows) == 1 and rows[0][1] == 1                        # audit row written, executed=1
    assert '"failed": true' in rows[0][0]
    narrate(f"Order 3 of 5 rejected: {len(sent)} sent, 1 failed, 2 never attempted, and the audit row still written")


def test_scheduler_does_not_claim_no_trades_on_failure(monkeypatch, tmp_db, caplog):
    """What: Runs the scheduler job when a cycle ends with a failed order.
    Why: The old message said 'no trades were placed', which was false after a partial failure.
    """
    import scheduler
    summary = {"trades": [{"order_id": "a"}, {"failed": True, "error": "x"}]}
    monkeypatch.setattr(scheduler, "run_rebalance_cycle", lambda **k: summary)
    with caplog.at_level("ERROR"):
        scheduler._job()
    assert "FAILED orders" in caplog.text and "no trades were placed" not in caplog.text


def _pos(sym, value, qty="10"):
    return type("P", (), {"symbol": sym, "qty": qty, "market_value": str(value)})()


def _on_target_positions(first):
    return [_pos(k, w * 10_000.0) for k, w in first["target_weights"].items() if k != "CASH"]


def test_out_of_universe_holding_is_ignored_by_default(monkeypatch, tmp_db, caplog):
    """What: Puts an unrelated $3,000 stock in an account that is otherwise exactly on target.
    Why: Regression test: a stock outside TICKERS (e.g. after swapping AMZN for META) used to trigger a rebalance on every run and distort order sizes. By default it is now ignored with a warning and never sold.
    """
    first = eng.run_rebalance_cycle(dry_run=True) if _stub_world(monkeypatch, FakeClient(cash=10_000.0)) is None else None
    positions = _on_target_positions(first) + [_pos("XYZ", 3_000)]
    client = FakeClient(positions=positions, cash=first["target_weights"]["CASH"] * 10_000.0)
    _stub_world(monkeypatch, client)
    with caplog.at_level("WARNING"):
        out = eng.run_rebalance_cycle(dry_run=True)
    assert out["trades"] == []                                  # no phantom drift, nothing sold
    assert "Ignoring holdings outside the universe" in caplog.text and "XYZ" in caplog.text
    narrate("Unrelated holding XYZ ignored with a warning: no phantom drift, nothing sold")


def test_out_of_universe_holding_is_sold_when_opted_in(monkeypatch, tmp_db):
    """What: Same account, but with LIQUIDATE_OUT_OF_UNIVERSE switched on.
    Why: The opt-in path for a dedicated account after a universe change: the old stock is sold in full, priced from the position itself, and the buys fit within the cash available.
    """
    first = eng.run_rebalance_cycle(dry_run=True) if _stub_world(monkeypatch, FakeClient(cash=10_000.0)) is None else None
    positions = _on_target_positions(first) + [_pos("XYZ", 3_000, qty="30")]
    client = FakeClient(positions=positions, cash=first["target_weights"]["CASH"] * 10_000.0)
    _stub_world(monkeypatch, client)
    monkeypatch.setattr(config, "LIQUIDATE_OUT_OF_UNIVERSE", True)
    out = eng.run_rebalance_cycle(dry_run=True)
    sells = [t for t in out["trades"] if t["symbol"] == "XYZ"]
    assert len(sells) == 1 and str(sells[0]["side"]).lower().endswith("sell") and sells[0]["qty"] == pytest.approx(30, rel=0.01)
    buys = sum(t["qty"] * t["limit_price"] for t in out["trades"] if str(t["side"]).lower().endswith("buy"))
    sold = sum(t["qty"] * t["limit_price"] for t in out["trades"] if str(t["side"]).lower().endswith("sell"))
    available = client._cash + sold
    assert buys <= available * 1.01                             # never buys more than cash + sale proceeds
    narrate(f"Opt-in liquidation: XYZ sold in full; buys ${buys:,.0f} within available ${available:,.0f}")

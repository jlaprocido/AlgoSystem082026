import json
import re
from types import SimpleNamespace

import pandas as pd
import pytest

from src.dashboard import build_dashboard as sma
from src.dashboard import build_orb_dashboard as ob
from src.risk import risk_manager as rm
from src.trading import executor

# jameslaprocido.com scrapes these from both dashboard pages -- they must never disappear
SCRAPED_LABELS = ["Equity", "Total PnL", "Drawdown from Peak", "Sharpe Ratio"]


def fill(ts, symbol, leg, side, qty, price):
    return {"timestamp": ts, "symbol": symbol, "strategy": leg, "side": side, "qty": str(qty),
            "status": "filled", "filled_qty": str(qty), "filled_avg_price": str(price), "filled_at": ts}


def note(ts, symbol, leg, status):
    return {"timestamp": ts, "symbol": symbol, "strategy": leg, "side": "", "qty": "0",
            "status": status, "filled_qty": "", "filled_avg_price": "", "filled_at": ""}


def stat_labels(page: str) -> list[str]:
    return re.findall(r'<div class="stat"><div class="label">([^<]*)</div>', page)


# --- realized P&L per leg ---

def test_leg_pnl_pairs_fills_and_attributes_extension():
    rows = [
        fill("2026-12-01T15:30:00+00:00", "SOXL", "orb", "buy", 10, 30.0),
        fill("2026-12-01T17:00:00+00:00", "SOXL", "orb", "sell", 10, 31.0),      # +10, win
        fill("2026-12-02T15:30:00+00:00", "TQQQ", "orb", "buy", 5, 80.0),
        note("2026-12-02T18:45:00+00:00", "TQQQ", "orb", "extended_overnight"),
        fill("2026-12-03T13:45:00+00:00", "TQQQ", "orb-ext", "sell", 5, 84.0),   # +20, all orb-ext
        fill("2026-12-04T15:30:00+00:00", "FAZ", "orb", "buy", 20, 20.0),
        fill("2026-12-04T16:00:00+00:00", "FAZ", "orb", "sell", 20, 19.5),       # stop-out, -10
        fill("2026-12-05T19:45:00+00:00", "SQQQ", "orb-macro", "buy", 10, 40.0),
        fill("2026-12-06T13:45:00+00:00", "SQQQ", "orb-macro", "sell", 10, 41.0),  # +10
        fill("2026-12-08T15:30:00+00:00", "TECL", "orb", "buy", 3, 90.0),        # still open
    ]
    pnl = ob.compute_leg_pnl(rows)

    assert pnl["orb"]["trades"] == 2
    assert pnl["orb"]["wins"] == 1
    assert pnl["orb"]["realized"] == pytest.approx(0.0)    # +10 then -10; open TECL not counted
    assert pnl["orb"]["win_rate"] == pytest.approx(0.5)
    assert pnl["orb-ext"] == {"trades": 1, "wins": 1, "win_rate": 1.0, "realized": pytest.approx(20.0)}
    assert pnl["orb-macro"]["realized"] == pytest.approx(10.0)


def test_leg_pnl_partial_sells_close_one_round_trip_and_unsorted_input():
    rows = [
        fill("2026-12-01T17:00:00+00:00", "SOXL", "orb", "sell", 4, 32.0),
        fill("2026-12-01T15:30:00+00:00", "SOXL", "orb", "buy", 10, 30.0),
        fill("2026-12-01T17:30:00+00:00", "SOXL", "orb", "sell", 6, 29.0),
    ]
    pnl = ob.compute_leg_pnl(rows)
    assert pnl["orb"]["trades"] == 1
    assert pnl["orb"]["realized"] == pytest.approx(4 * 2.0 - 6 * 1.0)


def test_leg_pnl_open_position_only_counts_nothing():
    pnl = ob.compute_leg_pnl([fill("2026-12-01T15:30:00+00:00", "SOXL", "orb", "buy", 10, 30.0)])
    assert all(b["trades"] == 0 and b["realized"] == 0 for b in pnl.values())
    assert "&mdash;" in ob.build_leg_card(pnl)


# --- backtest card ---

def test_backtest_card_pass_and_fail():
    results = {
        "backtest": {"generated_at": "2026-12-01T00:00:00+00:00", "data_start": "2024-01-02",
                     "data_end": "2026-11-27", "interval": "15m", "rvol_threshold": 2.0,
                     "legs": {"orb": {"sharpe": 1.2, "profit_factor": 1.3, "total_return": 0.2,
                                      "max_drawdown": 0.1, "n_trades": 100, "win_rate": 0.5}},
                     "walkforward": {"sharpe": 0.8}},
        "insample_mcpt": {"p_value": 0.01, "n_permutations": 1000, "metric": "profit_factor"},
        "walkforward_mcpt": {"p_value": 0.20, "n_permutations": 200, "metric": "profit_factor"},
    }
    card = ob.build_backtest_card(results)
    assert "passed</span> p = 0.010" in card
    assert "not passed</span> p = 0.200" in card
    assert "2024-01-02" in card and "2026-11-27" in card
    assert "Walk-forward" in card


def test_backtest_card_missing_file_message(tmp_path, monkeypatch):
    monkeypatch.setattr(ob, "BACKTEST_PATH", tmp_path / "nope.json")
    card = ob.build_backtest_card(ob.read_json(ob.BACKTEST_PATH, None))
    assert "Backtest not run yet" in card
    assert "data/orb/backtest_results.json" in card


def test_mcpt_verdict_boundary():
    assert "not passed" in ob.mcpt_verdict(0.05)   # p < 0.05 to pass, not <=
    assert "not run yet" in ob.mcpt_verdict(None)


# --- the not-live page and the SMA root page ---

@pytest.fixture
def orb_paths(tmp_path, monkeypatch):
    state = tmp_path / "orb"
    state.mkdir()
    for attr, name in [("ORB_DIR", ""), ("TRADE_LOG_PATH", "trade_log.csv"), ("POSITIONS_PATH", "positions.json"),
                       ("HALT_STATE_PATH", "halt_state.json"), ("SCAN_METRICS_PATH", "scan_metrics.json"),
                       ("BACKTEST_PATH", "backtest_results.json")]:
        monkeypatch.setattr(ob, attr, state / name if name else state)
    monkeypatch.setattr(ob, "OUTPUT_DIR", tmp_path / "public" / "orb")
    return state


def test_fallback_page_when_orb_keys_missing(orb_paths, monkeypatch):
    monkeypatch.delenv("ORB_ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ORB_ALPACA_API_SECRET", raising=False)
    (orb_paths / "halt_state.json").write_text(json.dumps({"halted": True, "reason": "max drawdown 15%"}))

    assert ob.main() == 0
    page = (ob.OUTPUT_DIR / "index.html").read_text(encoding="utf-8")
    labels = stat_labels(page)
    for label in SCRAPED_LABELS:
        assert label in labels
    assert 'class="updated"' in page
    assert "Not live yet" in page
    assert "Backtest not run yet" in page
    assert "HALTED" in page
    assert not (ob.OUTPUT_DIR / "backtest.json").exists()


def test_unexpected_error_still_writes_page_and_copies_backtest(orb_paths, monkeypatch):
    (orb_paths / "backtest_results.json").write_text(json.dumps({"walkforward_mcpt": {"p_value": 0.03}}))

    def boom(_client):
        raise RuntimeError("alpaca down")
    monkeypatch.setattr(ob, "get_orb_trading_client", lambda: object())
    monkeypatch.setattr(ob, "live_account_section", boom)

    assert ob.main() == 0
    page = (ob.OUTPUT_DIR / "index.html").read_text(encoding="utf-8")
    assert "Live numbers unavailable" in page
    assert set(SCRAPED_LABELS) <= set(stat_labels(page))
    assert json.loads((ob.OUTPUT_DIR / "backtest.json").read_text())["walkforward_mcpt"]["p_value"] == 0.03


class FakeSmaClient:
    def get_account(self):
        return SimpleNamespace(equity="10500", last_equity="10400")

    def get_portfolio_history(self, _req):
        # 2026-12-01..03 00:00 UTC; risk_manager shifts each back a day
        return SimpleNamespace(equity=[10000.0, 10200.0, 10400.0],
                               timestamp=[1764547200, 1764633600, 1764720000])

    def get_open_position(self, _symbol):
        return SimpleNamespace(qty="20")


def test_sma_root_page_keeps_scraped_markup(tmp_path, monkeypatch):
    monkeypatch.setattr(sma, "OUTPUT_DIR", tmp_path / "public")
    monkeypatch.setattr(sma, "TRADE_LOG_PATH", tmp_path / "none.csv")
    monkeypatch.setattr(sma, "get_alpaca_trading_client", lambda: FakeSmaClient())
    monkeypatch.setattr(sma, "get_bars", lambda *a, **k: pd.DataFrame(
        {"timestamp": pd.to_datetime(["2026-11-30", "2026-12-01", "2026-12-02"], utc=True), "close": [1.0, 1.1, 1.2]}))
    monkeypatch.setattr(rm, "HALT_STATE_PATH", tmp_path / "halt.json")
    monkeypatch.setattr(executor, "find_strategy_start_date", lambda *a, **k: None)

    sma.run()
    page = (tmp_path / "public" / "index.html").read_text(encoding="utf-8")
    assert stat_labels(page) == ["Equity", "Today's PnL", "Total PnL", "Drawdown from Peak", "Sharpe Ratio", "Position"]
    assert re.search(r'<p class="updated">Last updated: [^<]+ UTC</p>', page)
    assert 'href="./orb/"' in page

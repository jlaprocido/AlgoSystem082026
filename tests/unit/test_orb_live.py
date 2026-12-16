import csv
import datetime as dt
import itertools
import time
from types import SimpleNamespace

import pytest
from alpaca.trading.enums import OrderSide
from alpaca.trading.requests import LimitOrderRequest, TrailingStopOrderRequest

from src import config
from src.notifications import notifier
from src.risk import risk_manager as rm
from src.strategy import orb
from src.trading.orb import common, eod_summary, force_flat, signal_and_entry

# Fake Alpaca for the ORB entrypoints: just enough of TradingClient / StockHistoricalDataClient
# to run each job end to end, recording every call. It also enforces the one Alpaca rule that
# matters most here: closing a position while a stop order still holds the shares is rejected.


def _status(value):
    return SimpleNamespace(value=value)


class FakeTradingClient:
    def __init__(self, equity=10_000.0, last_equity=10_000.0, history=(10_000.0,), minutes_left=120, is_open=True):
        self.equity, self.last_equity, self.history = equity, last_equity, list(history)
        self.minutes_left, self.is_open = minutes_left, is_open
        self.positions = {}  # symbol -> dict(qty, price, unrealized_plpc)
        self.orders = {}
        self.calls = []      # ("submit", kind, symbol) / ("cancel", id) / ("close", symbol) / ("replace", id)
        self.calendar = []   # list of SimpleNamespace(date, close)
        self.buy_fill_qty = None  # None = fill fully; an int = partial fill
        self._ids = itertools.count(1)

    # --- account / clock ---
    def get_account(self):
        return SimpleNamespace(equity=str(self.equity), last_equity=str(self.last_equity))

    def get_portfolio_history(self, _req):
        return SimpleNamespace(equity=self.history, timestamp=list(range(len(self.history))))

    def get_clock(self):
        now = dt.datetime(2026, 12, 16, 15, 0, tzinfo=dt.timezone.utc)
        return SimpleNamespace(is_open=self.is_open, timestamp=now,
                               next_close=now + dt.timedelta(minutes=self.minutes_left))

    def get_calendar(self, _req):
        return self.calendar

    # --- positions ---
    def get_all_positions(self):
        return [SimpleNamespace(symbol=s, qty=str(p["qty"]), market_value=str(p["qty"] * p["price"]),
                                unrealized_plpc=str(p.get("plpc", 0.0)))
                for s, p in self.positions.items()]

    def close_position(self, symbol):
        self.calls.append(("close", symbol))
        if symbol not in self.positions:
            raise rm.APIError(f'{{"code": {rm.NO_POSITION_ERROR_CODE}, "message": "position not found"}}')
        if any(o.symbol == symbol and o.type == "trailing_stop" and o.status.value == "new" for o in self.orders.values()):
            raise rm.APIError('{"code": 40310000, "message": "insufficient qty available for order"}')
        pos = self.positions.pop(symbol)
        return self._order(symbol, "sell", pos["qty"], "market", "filled", pos["qty"], pos["price"])

    # --- orders ---
    def _order(self, symbol, side, qty, type_, status, filled_qty, price, **extra):
        oid = f"o{next(self._ids)}"
        o = SimpleNamespace(id=oid, symbol=symbol, side=OrderSide(side), qty=qty, type=type_,
                            status=_status(status), filled_qty=filled_qty,
                            filled_avg_price=price if filled_qty else None,
                            filled_at=dt.datetime.now(dt.timezone.utc) if filled_qty else None,
                            limit_price=extra.pop("limit_price", None),
                            client_order_id=extra.pop("client_order_id", oid), **extra)
        self.orders[oid] = o
        return o

    def submit_order(self, req):
        if isinstance(req, TrailingStopOrderRequest):
            self.calls.append(("submit", "trailing_stop", req.symbol))
            return self._order(req.symbol, "sell", req.qty, "trailing_stop", "new", 0, None,
                               trail_percent=req.trail_percent, time_in_force=req.time_in_force,
                               client_order_id=req.client_order_id)
        assert isinstance(req, LimitOrderRequest)
        self.calls.append(("submit", "limit", req.symbol))
        filled = req.qty if self.buy_fill_qty is None else self.buy_fill_qty
        status = "filled" if filled == req.qty else ("partially_filled" if filled else "new")
        if filled:
            self.positions[req.symbol] = {"qty": filled, "price": req.limit_price}
        return self._order(req.symbol, "buy", req.qty, "limit", status, filled, req.limit_price,
                           limit_price=req.limit_price, client_order_id=req.client_order_id)

    def get_order_by_id(self, oid):
        return self.orders[oid]

    def cancel_order_by_id(self, oid):
        self.calls.append(("cancel", oid))
        o = self.orders[oid]
        if o.status.value in ("filled", "canceled", "replaced"):
            raise rm.APIError('{"code": 42210000, "message": "order is already in filled state"}')
        o.status = _status("canceled")

    def replace_order_by_id(self, oid, req):
        self.calls.append(("replace", oid))
        old = self.orders[oid]
        old.status = _status("replaced")
        return self._order(old.symbol, "sell", old.qty, "trailing_stop", "new", 0, None,
                           trail_percent=req.trail, time_in_force=old.time_in_force)

    # --- test helpers ---
    def fire_stop(self, symbol, price):
        stop = next(o for o in self.orders.values()
                    if o.symbol == symbol and o.type == "trailing_stop" and o.status.value == "new")
        stop.status, stop.filled_qty, stop.filled_avg_price = _status("filled"), stop.qty, price
        stop.filled_at = dt.datetime.now(dt.timezone.utc)
        self.positions.pop(symbol)


class FakeDataClient:
    def __init__(self, prices):
        self.prices = prices  # symbol -> ask

    def get_stock_latest_quote(self, req):
        sym = req.symbol_or_symbols
        return {sym: SimpleNamespace(bid_price=self.prices[sym] - 0.01, ask_price=self.prices[sym])}


SIGNAL = {"direction": "bull", "rvol": 2.5, "or_high": 10.0, "or_low": 9.0, "vwap": 9.8, "latest_price": 10.2,
          "underlying": "QQQ", "symbol": "TQQQ",
          "all_sectors": {"QQQ": {"direction": "bull", "rvol": 2.5, "or_high": 10.0, "or_low": 9.0,
                                  "vwap": float("nan"), "latest_price": 10.2}}}
NO_SIGNAL = {"direction": None, "rvol": None, "underlying": None, "symbol": None,
             "all_sectors": {"QQQ": {"direction": None, "rvol": 1.2, "or_high": 1, "or_low": 1, "vwap": 1, "latest_price": 1}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Point every ORB state file (and the SMA halt file) at tmp_path, stub clients and notifier."""
    for name, fname in [("STATE_DIR", ""), ("TRADE_LOG_PATH", "trade_log.csv"), ("POSITIONS_PATH", "positions.json"),
                        ("HALT_PATH", "halt_state.json"), ("SCAN_METRICS_PATH", "scan_metrics.json"),
                        ("EOD_STATE_PATH", "eod_summary_state.json")]:
        monkeypatch.setattr(common, name, tmp_path / "orb" / fname if fname else tmp_path / "orb")
    monkeypatch.setattr(rm, "HALT_STATE_PATH", tmp_path / "risk" / "halt_state.json")

    e = SimpleNamespace(tc=FakeTradingClient(), dc=FakeDataClient({"TQQQ": 45.0, "SQQQ": 20.0, "SOXL": 35.0, "QQQ": 500.0}),
                        notes=[], topics=[], signal=dict(SIGNAL), tmp=tmp_path)
    monkeypatch.setattr(common, "clients", lambda: (e.tc, e.dc))
    monkeypatch.setattr(common, "fetch_underlying_bars", lambda: {})
    monkeypatch.setattr(signal_and_entry.orb, "scan_universe", lambda bars: e.signal)
    monkeypatch.setattr(config, "NTFY_TOPIC_ORB", "orb-topic")
    monkeypatch.setattr(notifier, "send_notification", lambda msg, topic=None: (e.notes.append(msg), e.topics.append(topic)))
    # unfilled orders make reconcile_fill/wait_for_terminal poll -- fast-forward the clock instead
    clock = itertools.count(0, 30)
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    hhmm = iter(f"{h:02d}00" for h in range(9, 24))
    monkeypatch.setattr(common, "_now_hhmm", lambda: next(hhmm))
    return e


def rows(env):
    with open(common.TRADE_LOG_PATH, newline="") as f:
        return list(csv.DictReader(f))


def fills(env, side=None):
    return [r for r in rows(env) if r["status"] == "filled" and (side is None or r["side"] == side)]


def stop_orders(tc, status="new"):
    return [o for o in tc.orders.values() if o.type == "trailing_stop" and o.status.value == status]


# --- entry ---

def test_entry_sizes_at_25pct_of_10k_and_places_native_2pct_gtc_trailing_stop(env):
    signal_and_entry.run()
    buy = next(o for o in env.tc.orders.values() if o.type == "limit")
    assert buy.qty == 55                       # 10,000 * 0.25 // 45.00
    assert buy.limit_price == pytest.approx(45.04)  # round(45.00 * 1.001, 2)
    (stop,) = stop_orders(env.tc)
    assert stop.trail_percent == 2.0 and stop.time_in_force.value == "gtc" and stop.qty == 55
    pos = common.load_positions()["TQQQ"]
    assert pos == {**pos, "leg": "orb", "qty": 55, "stop_order_id": stop.id, "trail_pct": 0.02, "hold_overnight": False}
    (fill,) = fills(env, "buy")
    assert fill["strategy"] == "orb" and fill["symbol"] == "TQQQ"
    assert "BUY 55 TQQQ" in env.notes[-1]


def test_scan_metrics_recorded_and_nan_is_json_safe(env):
    signal_and_entry.run()
    (scan,) = common.load_json(common.SCAN_METRICS_PATH, [])
    assert scan["chosen"] == "QQQ" and scan["symbol"] == "TQQQ" and scan["sectors"]["QQQ"]["vwap"] is None


def test_scan_metrics_keeps_last_60(env):
    common.save_json(common.SCAN_METRICS_PATH, [{"i": i} for i in range(60)])
    env.signal = dict(NO_SIGNAL)
    signal_and_entry.run()
    hist = common.load_json(common.SCAN_METRICS_PATH, [])
    assert len(hist) == 60 and hist[0] == {"i": 1}


def test_no_signal_logs_and_notifies(env):
    env.signal = dict(NO_SIGNAL)
    signal_and_entry.run()
    assert [r["status"] for r in rows(env)] == ["no_signal"]
    assert "no signal" in env.notes[-1] and env.tc.orders == {}


def test_no_entry_while_a_position_is_held(env):
    signal_and_entry.run()
    n_orders = len(env.tc.orders)
    signal_and_entry.run()
    assert len(env.tc.orders) == n_orders


def test_partial_fill_cancels_remainder_and_sizes_stop_to_filled_qty(env):
    env.tc.buy_fill_qty = 20
    signal_and_entry.run()
    buy = next(o for o in env.tc.orders.values() if o.type == "limit")
    assert ("cancel", buy.id) in env.tc.calls
    assert stop_orders(env.tc)[0].qty == 20 and common.load_positions()["TQQQ"]["qty"] == 20


def test_zero_fill_gives_up_without_a_stop(env):
    env.tc.buy_fill_qty = 0
    signal_and_entry.run()
    assert stop_orders(env.tc) == [] and common.load_positions() == {}


def test_stop_out_reconciles_then_same_day_reentry_gets_a_new_client_order_id(env):
    signal_and_entry.run()
    env.tc.fire_stop("TQQQ", 44.0)
    signal_and_entry.run()
    sells = fills(env, "sell")
    assert len(sells) == 1 and sells[0]["strategy"] == "orb" and sells[0]["filled_avg_price"] == "44.0"
    buys = [o for o in env.tc.orders.values() if o.type == "limit"]
    assert len(buys) == 2 and buys[0].client_order_id != buys[1].client_order_id
    assert any("trailing stop filled" in n for n in env.notes)


def test_reconcile_clears_state_after_stop_fill(env):
    signal_and_entry.run()
    env.tc.fire_stop("TQQQ", 44.0)
    common.reconcile_positions(env.tc)
    assert common.load_positions() == {}
    assert fills(env, "sell")[0]["client_order_id"].startswith("TQQQ-orb-stop-")


# --- force flat ---

def test_force_flat_cancels_stop_before_closing_and_logs_the_sell_under_the_leg(env):
    signal_and_entry.run()
    stop_id = common.load_positions()["TQQQ"]["stop_order_id"]
    force_flat.run()
    assert env.tc.calls.index(("cancel", stop_id)) < env.tc.calls.index(("close", "TQQQ"))
    (sell,) = fills(env, "sell")
    assert sell["strategy"] == "orb" and sell["symbol"] == "TQQQ"
    assert "force_flat" in [r["status"] for r in rows(env)]
    assert common.load_positions() == {} and env.tc.positions == {}


def test_force_flat_keeps_overnight_positions(env):
    common.save_positions({"SOXL": {"leg": "orb-ext", "qty": 10, "entry_price": 35.0, "entry_time": "x",
                                    "stop_order_id": None, "trail_pct": 0.05, "hold_overnight": True}})
    env.tc.positions["SOXL"] = {"qty": 10, "price": 36.0}
    force_flat.run()
    assert ("close", "SOXL") not in env.tc.calls and "SOXL" in common.load_positions()


def test_close_uses_stop_fill_when_stop_fired_first(env):
    signal_and_entry.run()
    stop = stop_orders(env.tc)[0]
    stop.status, stop.filled_qty, stop.filled_avg_price = _status("filled"), stop.qty, 44.5
    # broker position still shows (race) -- close_leg must not double-sell
    common.close_leg(env.tc, "TQQQ", "force_flat")
    assert ("close", "TQQQ") not in env.tc.calls
    assert fills(env, "sell")[0]["filled_avg_price"] == "44.5"


# --- guards ---

def test_early_close_guard_flattens_instead_of_entering(env):
    signal_and_entry.run()
    env.tc.minutes_left = 30  # e.g. 11:30 CT on a 12:00 CT early-close day
    env.signal = dict(SIGNAL)
    signal_and_entry.run()
    assert common.load_positions() == {} and ("close", "TQQQ") in env.tc.calls
    assert len([o for o in env.tc.orders.values() if o.type == "limit"]) == 1
    assert "early close" in env.notes[-1]


def test_drawdown_breach_halts_with_orb_halt_file_only(env):
    signal_and_entry.run()
    env.tc.equity, env.tc.history = 8_000.0, [10_000.0]
    signal_and_entry.run()
    assert rm.is_halted(path=common.HALT_PATH)
    assert not rm.HALT_STATE_PATH.exists()   # the SMA bot's halt file is untouched
    assert env.tc.positions == {} and common.load_positions() == {}
    assert any(r["status"].startswith("max_drawdown_breach_") for r in rows(env))
    signal_and_entry.run()                   # halted: no new orders
    assert len([o for o in env.tc.orders.values() if o.type == "limit"]) == 1


def test_market_closed_logs_and_does_nothing(env):
    env.tc.is_open = False
    signal_and_entry.run()
    assert [r["status"] for r in rows(env)] == ["market_closed"] and env.tc.orders == {}


def test_notifications_go_to_the_orb_topic(env):
    signal_and_entry.run()
    assert env.topics and set(env.topics) == {"orb-topic"}
    assert all(n.startswith("ORB bot: ") for n in env.notes)


# --- EOD summary ---

def test_eod_summary_sends_once_per_day(env, monkeypatch):
    monkeypatch.setattr(rm, "get_real_equity_history", lambda c: ([dt.date(2026, 12, 1)], [10_000.0]))
    env.tc.equity, env.tc.last_equity = 10_100.0, 10_000.0
    signal_and_entry.run()
    eod_summary.run()
    eod_summary.run()
    eods = [n for n in env.notes if "EOD" in n]
    assert len(eods) == 1 and "+1.00%" in eods[0] and "56 TQQQ (orb" in eods[0]  # 10,100 * 0.25 // 45

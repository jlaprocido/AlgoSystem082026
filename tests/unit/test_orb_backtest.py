import datetime as dt

import numpy as np
import pandas as pd
import pytest

from src.data import economic_calendar as cal
from src.strategy import orb
from tests.orb import orb as bt

# Unit tests for the ORB backtest engine (tests/orb/orb.py). The research scripts themselves
# need Alpaca data; these pin down the parts that have to match the live rules exactly.


# ---------------------------------------------------------------------------
# Synthetic 15-minute bars
# ---------------------------------------------------------------------------

def _session_bars(session: dt.date, closes, volumes, n_bars: int = bt.N_SLOTS) -> list[dict]:
    """Regular-hours 15m bars for one session, stored in UTC like Alpaca's."""
    times = pd.date_range(f"{session} 09:30", periods=n_bars, freq="15min", tz=orb.EXCHANGE_TZ)
    rows, prev = [], closes[0]
    for t, c, v in zip(times, closes, volumes):
        o = prev
        rows.append({"timestamp": t.tz_convert("UTC"), "open": o, "high": max(o, c) + 0.05,
                     "low": min(o, c) - 0.05, "close": c, "volume": v})
        prev = c
    return rows


def random_underlyings(n_sessions: int = 30, seed: int = 7, early_session: int | None = None,
                       missing_bar: tuple[int, int] | None = None) -> dict:
    """Random-walk bars for the 4 underlyings, with opening-range volume spikes and trends so a
    good share of scans actually fire, plus an optional early close and a missing bar."""
    rng = np.random.default_rng(seed)
    sessions = pd.bdate_range("2026-01-05", periods=n_sessions).date
    out = {}
    for ui, u in enumerate(orb.ETF_UNIVERSE):
        rows, price = [], 100.0 + 10 * ui
        for si, s in enumerate(sessions):
            n_bars = 14 if si == early_session else bt.N_SLOTS
            drift = rng.choice([-0.4, 0.0, 0.4])
            closes = price + np.cumsum(rng.normal(drift, 0.3, n_bars))
            volumes = rng.integers(800, 1200, n_bars).astype(float)
            volumes[:2] *= rng.choice([1.0, 2.2, 3.5, 5.0])        # opening-range spike
            bars = _session_bars(s, closes, volumes, n_bars)
            if missing_bar is not None and missing_bar[0] == si:
                bars.pop(missing_bar[1])
            rows += bars
            price = float(closes[-1])
        out[u] = orb.regular_hours(pd.DataFrame(rows))
    return out


# ---------------------------------------------------------------------------
# 1. fast path == orb.compute_signal / orb.scan_universe
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("threshold", [orb.RVOL_THRESHOLD, 1.5])
def test_vectorized_signals_match_compute_signal_and_scan_universe(monkeypatch, threshold):
    monkeypatch.setattr(orb, "RVOL_THRESHOLD", threshold)
    und = random_underlyings(early_session=12, missing_bar=(15, 5))
    prep = bt.prepare(und, bt.synthetic_etfs(und))
    entries = bt.choose_entries(prep, threshold)
    fired = 0
    for s, session in enumerate(prep["sessions"]):
        for si, k in enumerate(bt.SCAN_SLOTS):
            open_et = pd.Timestamp(dt.datetime.combine(session, orb.SESSION_OPEN), tz=orb.EXCHANGE_TZ)
            scan_time = (open_et + pd.Timedelta(minutes=15 * k)).tz_convert("UTC")
            # what the live job sees at the scan: every bar that has closed (started before T)
            frames = {u: df[pd.to_datetime(df["timestamp"], utc=True) < scan_time] for u, df in und.items()}
            for ui, u in enumerate(bt.UNDERLYINGS):
                live = orb.compute_signal(frames[u])
                d = prep["signals"]["direction"][si, s, ui]
                rv = prep["signals"]["rvol"][s, ui]
                fast_dir = {1: "bull", -1: "bear", 0: None}[int(d)] if rv >= threshold else None
                assert fast_dir == live["direction"], (session, k, u)
                if live["or_high"] is not None:
                    assert (live["rvol"] is None) == bool(np.isnan(rv)), (session, k, u)
                    if live["rvol"] is not None:
                        assert live["rvol"] == pytest.approx(rv)
                    for f in ("or_high", "or_low", "vwap", "latest_price"):
                        assert prep["signals"][f][si, s, ui] == pytest.approx(live[f]), (session, k, u, f)
            chosen = orb.scan_universe(frames)
            assert entries[s][si] == chosen["symbol"], (session, k)
            fired += chosen["symbol"] is not None
    assert fired >= 10                              # the comparison actually covered real signals
    assert bool(prep["early"][12]) and int(prep["last_slot"][12]) == 13


# ---------------------------------------------------------------------------
# Hand-built panels for the simulation tests
# ---------------------------------------------------------------------------

def _flat_prep(n: int = 3, price: float = 100.0) -> dict:
    """Every ETF flat at `price` (high == low == price, so no stop ever triggers by itself)."""
    etf = {sym: {k: np.full((n, bt.N_SLOTS), price) for k in ("open", "high", "low", "close", "volume")}
           for sym in orb.ALL_ETF_SYMBOLS}
    return {"sessions": list(pd.bdate_range("2026-03-02", periods=n).date), "etf": etf,
            "last_slot": np.full(n, bt.N_SLOTS - 1), "early": np.zeros(n, dtype=bool),
            "guard_slot": [None] * n, "macro": [None] * n}


def _bar(prep, sym, s, j, o, h, l, c):
    p = prep["etf"][sym]
    p["open"][s, j], p["high"][s, j], p["low"][s, j], p["close"][s, j] = o, h, l, c


def _entries(n, s=0, scan=0, sym="SOXL"):
    e = [[None] * len(bt.SCAN_SLOTS) for _ in range(n)]
    e[s][scan] = sym
    return e


def _net(entry, exit_):
    return exit_ / entry - 1 - 2 * bt.COST_PER_SIDE


def test_schedule_maps_to_the_right_bars():
    assert bt.SCAN_SLOTS == [4, 8, 12, 16]           # 10:30, 11:30, 12:30, 13:30 ET opens
    assert bt.EXTEND_CHECK_SLOT == 20                 # 14:30 ET bar, closes 14:45 ET
    assert bt.FORCE_FLAT_SLOT == 24                   # 15:30 ET open
    assert bt.MACRO_SLOT == 25 and bt.MACRO_PRICE_SLOT == 24
    assert bt.OVERNIGHT_EXIT_SLOT == 0                # 09:30 ET bar, closes 09:45 ET


# ---------------------------------------------------------------------------
# 2. trailing stop
# ---------------------------------------------------------------------------

def test_gap_through_stop_exits_at_the_open_not_the_stop():
    prep = _flat_prep()
    _bar(prep, "SOXL", 0, 4, 100, 101, 99.5, 101)     # entry bar: hwm -> 101, stop -> 98.98
    _bar(prep, "SOXL", 0, 5, 95, 95.5, 94, 95)        # opens below the stop
    trades = bt.simulate(prep, _entries(3))
    assert len(trades) == 1
    t = trades[0]
    assert (t["reason"], t["exit_price"], t["leg"]) == ("stop_gap", 95, "orb")
    assert t["net"] == pytest.approx(_net(100, 95))   # a 5% loss on a 2% stop: not floored


def test_stop_is_checked_before_the_same_bars_high_raises_it():
    prep = _flat_prep()
    _bar(prep, "SOXL", 0, 4, 100, 105, 97.9, 104)     # high and low both in the entry bar
    trades = bt.simulate(prep, _entries(3))
    # conservative ordering: the stop is still 98 (from the 100 entry) when the low is checked,
    # not 105 * 0.98 = 102.9
    assert trades[0]["reason"] == "stop" and trades[0]["exit_price"] == pytest.approx(98.0)


def test_trail_follows_the_high_water_mark_and_later_scan_reenters():
    prep = _flat_prep()
    _bar(prep, "SOXL", 0, 4, 100, 110, 100, 110)      # hwm 110
    _bar(prep, "SOXL", 0, 5, 109, 109, 107, 107)      # stop 107.8 -> hit at 107.8
    entries = [["SOXL", "TQQQ", None, None]] + [[None] * 4 for _ in range(2)]
    trades = bt.simulate(prep, entries)
    assert trades[0]["exit_price"] == pytest.approx(110 * 0.98) and trades[0]["reason"] == "stop"
    # flat after the stop -> the 11:30 ET scan buys again, and that one is force-flattened
    assert trades[1]["symbol"] == "TQQQ" and trades[1]["reason"] == "force_flat"


# ---------------------------------------------------------------------------
# 3. force flat, extension, overnight exit
# ---------------------------------------------------------------------------

def test_force_flat_at_the_1530_et_open():
    prep = _flat_prep()
    _bar(prep, "SOXL", 0, bt.FORCE_FLAT_SLOT, 100.4, 100.4, 100.4, 100.4)
    trades = bt.simulate(prep, _entries(3, scan=3))  # 13:30 ET entry
    assert len(trades) == 1
    assert trades[0]["reason"] == "force_flat" and trades[0]["exit_price"] == 100.4
    assert trades[0]["exit_session"] == 0


def test_extension_holds_overnight_and_exits_at_the_0945_close():
    prep = _flat_prep()
    for j in range(5, 26):                            # steady +2% after entry, no pullbacks
        _bar(prep, "SOXL", 0, j, 102, 102, 102, 102)
    _bar(prep, "SOXL", 1, 0, 103, 104.5, 102.5, 104)  # next morning: above the 5% trail
    trades = bt.simulate(prep, _entries(3))
    assert len(trades) == 1
    t = trades[0]
    assert (t["leg"], t["reason"], t["exit_session"], t["exit_price"]) == ("orb-ext", "overnight_exit", 1, 104)


def test_extension_needs_the_profit_threshold():
    prep = _flat_prep()
    for j in range(5, 26):
        _bar(prep, "SOXL", 0, j, 101, 101, 101, 101)  # +1% < EXTEND_PROFIT_MIN
    trades = bt.simulate(prep, _entries(3))
    assert trades[0]["leg"] == "orb" and trades[0]["reason"] == "force_flat"


def test_overnight_gap_below_the_5pct_trail_sells_at_the_open():
    prep = _flat_prep()
    for j in range(5, 26):
        _bar(prep, "SOXL", 0, j, 102, 102, 102, 102)
    _bar(prep, "SOXL", 1, 0, 90, 91, 89, 90)          # gap far below 102 * 0.95 = 96.9
    t = bt.simulate(prep, _entries(3))[0]
    assert (t["reason"], t["exit_price"]) == ("overnight_gap_stop", 90)
    assert t["net"] == pytest.approx(_net(100, 90))   # -10%, not capped at -5%


# ---------------------------------------------------------------------------
# 4. macro carry
# ---------------------------------------------------------------------------

def test_macro_plan_buys_the_session_before_an_event():
    event = dt.date(2026, 12, 4)                      # NFP
    assert "NFP" in cal.get_events_on(event)
    sessions = list(pd.bdate_range(end=event, periods=25).date)
    n = len(sessions)
    qqq = {"close": np.full((n, bt.N_SLOTS), 500.0)}
    daily_close = np.linspace(480, 500, n)            # rising -> today's price above the SMA
    plan = bt.macro_plan(sessions, np.zeros(n, dtype=bool), qqq, daily_close)
    assert plan[n - 2] == orb.MACRO_PAIR["bull"]      # 2026-12-03, the session before
    # earlier pre-event sessions in this window have < 20 prior closes -> no direction
    assert all(p is None for i, p in enumerate(plan) if i != n - 2)

    qqq["close"][n - 2, bt.MACRO_PRICE_SLOT] = 450.0  # below the SMA -> bear
    assert bt.macro_plan(sessions, np.zeros(n, dtype=bool), qqq, daily_close)[n - 2] == orb.MACRO_PAIR["bear"]

    early = np.zeros(n, dtype=bool)
    early[n - 2] = True                               # no macro entry on an early-close day
    assert bt.macro_plan(sessions, early, qqq, daily_close)[n - 2] is None


def test_macro_carry_enters_1545_and_exits_next_morning():
    prep = _flat_prep()
    prep["macro"][0] = "TQQQ"
    _bar(prep, "TQQQ", 0, bt.MACRO_SLOT, 100, 100.5, 99.8, 100.2)
    _bar(prep, "TQQQ", 1, 0, 101, 101.5, 100.5, 101.2)
    trades = bt.simulate(prep, [[None] * 4 for _ in range(3)])
    assert len(trades) == 1
    t = trades[0]
    assert (t["leg"], t["entry_session"], t["exit_session"]) == ("orb-macro", 0, 1)
    assert (t["entry_price"], t["exit_price"], t["reason"]) == (100, 101.2, "overnight_exit")


def test_macro_skipped_when_the_same_symbol_is_already_extended():
    prep = _flat_prep()
    prep["macro"][0] = "TQQQ"
    for j in range(5, 26):
        _bar(prep, "TQQQ", 0, j, 102, 102, 102, 102)
    trades = bt.simulate(prep, _entries(3, sym="TQQQ"))
    assert [t["leg"] for t in trades] == ["orb-ext"]


# ---------------------------------------------------------------------------
# 5. early close
# ---------------------------------------------------------------------------

def test_early_close_flattens_at_the_first_scan_within_45_min_and_skips_extension():
    assert bt.early_close_guard(13) == 12             # 13:00 ET close -> the 12:30 ET scan
    assert bt.early_close_guard(25) is None
    prep = _flat_prep()
    prep["last_slot"][0], prep["early"][0], prep["guard_slot"][0] = 13, True, 12
    for k in ("open", "high", "low", "close"):
        prep["etf"]["SOXL"][k][0, 14:] = np.nan       # no bars after the 12:45 bar
    for j in range(5, 14):
        _bar(prep, "SOXL", 0, j, 103, 103, 103, 103)  # +3%: would extend on a normal day
    entries = [["SOXL", None, "SOXS", None]] + [[None] * 4 for _ in range(2)]
    trades = bt.simulate(prep, entries)
    assert len(trades) == 1                           # the 12:30 scan flattened instead of buying
    t = trades[0]
    assert (t["leg"], t["reason"], t["exit_session"], t["exit_price"]) == ("orb", "early_close_flatten", 0, 103)


# ---------------------------------------------------------------------------
# 6. results bookkeeping
# ---------------------------------------------------------------------------

def test_daily_returns_book_25pct_per_position_on_the_exit_session():
    trades = [{"leg": "orb", "exit_session": 0, "net": 0.04}, {"leg": "orb-macro", "exit_session": 1, "net": -0.02}]
    d = bt.daily_returns(trades, 3)
    assert d["combined"].tolist() == pytest.approx([0.01, -0.005, 0.0])


def test_synthetic_bear_etf_mirrors_the_underlying():
    und = random_underlyings(n_sessions=3)["QQQ"]
    bull, bear = bt.synthetic_etf_bars(und, 3.0), bt.synthetic_etf_bars(und, -3.0)
    assert (bear["high"] >= bear["low"]).all() and (bull["high"] >= bull["low"]).all()
    r_u = und["close"].iloc[1] / und["close"].iloc[0] - 1
    assert bull["close"].iloc[1] / bull["close"].iloc[0] - 1 == pytest.approx(3 * r_u, rel=1e-9)
    assert bear["close"].iloc[1] / bear["close"].iloc[0] - 1 == pytest.approx(-3 * r_u, rel=1e-9)


def test_save_results_merges_keys(tmp_path):
    path = tmp_path / "backtest_results.json"
    bt.save_results("backtest", {"x": float("nan")}, path=path)
    bt.save_results("insample_mcpt", {"p_value": 0.2}, path=path)
    import json
    data = json.loads(path.read_text())
    assert data == {"backtest": {"x": None}, "insample_mcpt": {"p_value": 0.2}}


# ---------------------------------------------------------------------------
# 7. macro calendar sanity
# ---------------------------------------------------------------------------

def test_calendar_dates_are_sorted_weekdays_with_full_coverage():
    for name, dates in (("NFP", cal._NFP), ("CPI", cal._CPI), ("FOMC", cal._FOMC)):
        assert dates == sorted(dates), name
        assert len(set(dates)) == len(dates), name
        assert all(d.weekday() < 5 for d in dates), name
        assert min(dates) >= dt.date(2020, 8, 1), name
        for year in range(2021, 2028):
            count = sum(d.year == year for d in dates)
            if name == "FOMC":
                assert count == 8, (name, year)
            else:
                # 2025 has 11: the October 2025 reports were cancelled by the government shutdown
                assert count == (11 if year == 2025 else 12), (name, year)
    assert cal.macro_calendar_ends() >= dt.date(2027, 12, 1)
    assert cal.get_events_on(dt.date(2026, 12, 9)) == ["FOMC"]

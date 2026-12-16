import datetime as dt

import pandas as pd

from src.strategy import orb

# Synthetic 15-minute bars: 20 quiet history sessions, then "today". Times are built in ET and
# stored as UTC, exactly like Alpaca's bars. Pre-market and after-hours bars are included on
# purpose -- Alpaca's minute bars really do contain them.


def _bars(session: dt.date, start: str, end: str, price: float, volume: float, step="15min") -> list[dict]:
    times = pd.date_range(f"{session} {start}", f"{session} {end}", freq=step, tz=orb.EXCHANGE_TZ, inclusive="left")
    return [{"timestamp": t.tz_convert("UTC"), "open": price, "high": price + 0.1, "low": price - 0.1,
             "close": price, "volume": volume} for t in times]


def _frame(today_rows: list[dict], n_hist: int = 20, hist_volume: float = 100.0) -> pd.DataFrame:
    rows = []
    sessions = pd.bdate_range(end=dt.date(2026, 12, 1), periods=n_hist + 1).date
    for s in sessions[:-1]:
        rows += _bars(s, "04:00", "09:30", 100.0, 5_000.0)        # heavy pre-market volume
        rows += _bars(s, "09:30", "16:00", 100.0, hist_volume)
        rows += _bars(s, "16:00", "20:00", 100.0, 5_000.0)        # heavy after-hours volume
    rows += today_rows
    return pd.DataFrame(rows)


TODAY = dt.date(2026, 12, 2)


def _today_breakout(orb_volume: float, later_price: float) -> list[dict]:
    rows = _bars(TODAY, "04:00", "09:30", 100.0, 5_000.0)
    rows += _bars(TODAY, "09:30", "10:00", 100.0, orb_volume)     # opening range 99.9-100.1
    rows += _bars(TODAY, "10:00", "10:30", later_price, 100.0)    # 10:00 and 10:15 bars
    return rows


def test_regular_hours_drops_extended_hours_and_groups_by_et_date():
    df = orb.regular_hours(_frame(_today_breakout(300.0, 101.0)))
    t = pd.to_datetime(df["timestamp"], utc=True).dt.tz_convert(orb.EXCHANGE_TZ).dt.time
    assert t.min() == dt.time(9, 30)
    assert t.max() < dt.time(16, 0)
    assert df["session"].iloc[-1] == TODAY


def test_bull_breakout_fires_with_rvol_from_regular_hours_only():
    df = orb.regular_hours(_frame(_today_breakout(orb_volume=300.0, later_price=101.0)))
    sig = orb.compute_signal(df)
    # opening range is 2 x 15-min bars: 600 today vs. 200 per history session -> 3x.
    # Had pre-market bars leaked in, both sides would be ~5,000-volume bars and RVOL ~1x.
    assert sig["rvol"] == 3.0
    assert sig["or_high"] == 100.1
    assert sig["direction"] == "bull"


def test_bear_breakout():
    df = orb.regular_hours(_frame(_today_breakout(orb_volume=300.0, later_price=99.0)))
    assert orb.compute_signal(df)["direction"] == "bear"


def test_no_signal_below_rvol_threshold():
    df = orb.regular_hours(_frame(_today_breakout(orb_volume=150.0, later_price=101.0)))
    sig = orb.compute_signal(df)
    assert sig["rvol"] == 1.5
    assert sig["direction"] is None


def test_no_signal_before_opening_range_completes():
    rows = _bars(TODAY, "09:30", "10:00", 100.0, 300.0)   # 09:30 and 09:45 bars only
    sig = orb.compute_signal(orb.regular_hours(_frame(rows)))
    assert sig["direction"] is None and sig["rvol"] is None


def test_scan_picks_highest_rvol_among_sectors_that_broke_out():
    strong_no_break = orb.regular_hours(_frame(_today_breakout(orb_volume=500.0, later_price=100.0)))  # 5x, inside range
    weak_break = orb.regular_hours(_frame(_today_breakout(orb_volume=250.0, later_price=101.0)))       # 2.5x, bull
    strong_break = orb.regular_hours(_frame(_today_breakout(orb_volume=400.0, later_price=99.0)))      # 4x, bear
    result = orb.scan_universe({"QQQ": strong_no_break, "XLF": weak_break, "SOXX": strong_break})
    assert result["underlying"] == "SOXX"
    assert result["symbol"] == "SOXS"
    assert set(result["all_sectors"]) == {"QQQ", "XLF", "SOXX"}


def test_scan_with_no_signal():
    flat = orb.regular_hours(_frame(_today_breakout(orb_volume=100.0, later_price=100.0)))
    result = orb.scan_universe({"QQQ": flat})
    assert result["direction"] is None and result["symbol"] is None
    assert "QQQ" in result["all_sectors"]


def test_macro_direction():
    closes = [100.0] * 20
    assert orb.macro_direction(closes, 101.0) == "bull"
    assert orb.macro_direction(closes, 99.0) == "bear"
    assert orb.macro_direction(closes, 100.0) is None
    assert orb.macro_direction(closes[:19], 101.0) is None

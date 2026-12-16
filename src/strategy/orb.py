import datetime as dt

import pandas as pd

# Signal logic for the multi-sector leveraged-ETF Opening Range Breakout (ORB) strategy.
# Signal logic only -- no orders, no state. Both the live entrypoints (src/trading/orb/) and the
# research backtest (tests/orb/) import from here, so the rule that trades live is the exact rule
# that gets backtested.
#
# Three legs, each tagged separately in the trade log:
#   "orb"       -- intraday: the sector with the strongest opening-range breakout (highest RVOL
#                  among sectors that actually broke out, confirmed by VWAP) -> buy its 3x bull or
#                  bear ETF, 2% trailing stop, flat by 14:30 CT
#   "orb-ext"   -- overnight extension: an "orb" position up >= 1.5% at 13:45 CT is held overnight
#                  on a wider 5% trailing stop and sold at 08:45 CT the next session
#   "orb-macro" -- macro carry: the session before an NFP / FOMC / CPI date, hold TQQQ or SQQQ
#                  overnight (direction from QQQ vs. its 20-day SMA), sold at 08:45 CT next session
#
# All times below are America/New_York, because that's the exchange clock and the timestamps
# Alpaca returns convert to it cleanly. The cron schedule (America/Chicago) is one hour earlier.

# Four sector pairs -- always long a bull or bear wrapper, never short anything directly.
ETF_UNIVERSE: dict[str, dict[str, str]] = {
    "QQQ":  {"bull": "TQQQ", "bear": "SQQQ"},  # Nasdaq 100
    "XLK":  {"bull": "TECL", "bear": "TECS"},  # Technology
    "XLF":  {"bull": "FAS",  "bear": "FAZ"},   # Financials
    "SOXX": {"bull": "SOXL", "bear": "SOXS"},  # Semiconductors
}
ALL_ETF_SYMBOLS = [sym for pair in ETF_UNIVERSE.values() for sym in (pair["bull"], pair["bear"])]

MACRO_UNDERLYING = "QQQ"
MACRO_PAIR = ETF_UNIVERSE[MACRO_UNDERLYING]

EXCHANGE_TZ = "America/New_York"
SESSION_OPEN = dt.time(9, 30)
SESSION_CLOSE = dt.time(16, 0)
ORB_WINDOW_MIN = 30             # opening range = 09:30-10:00 ET (08:30-09:00 CT)

RVOL_THRESHOLD = 2.0            # today's opening-range volume must be >= 2x its recent average
RVOL_LOOKBACK_DAYS = 20         # sessions in that average
MACRO_TREND_WINDOW = 20         # SMA length (daily closes) for the macro-carry direction

TARGET_ALLOCATION_PCT = 0.25    # 25% of equity per position (intraday and macro alike)
MAX_TOTAL_EXPOSURE_PCT = 0.50   # an extended position + a macro carry can overlap one night
TRAILING_STOP_PCT = 0.02        # intraday trailing stop, held by Alpaca (native trailing_stop order)
OVERNIGHT_STOP_PCT = 0.05       # wider overnight trail, for both overnight legs
EXTEND_PROFIT_MIN = 0.015       # unrealized gain needed at 13:45 CT to hold an "orb" trade overnight
MAX_DRAWDOWN_PCT = 0.15         # account-level kill switch, cleared by hand (same as the SMA bot)

# Live schedule, America/Chicago (cron-job.org). The backtest aligns its 15-minute bars to these.
SCHEDULE_CT = {
    "overnight_exit": dt.time(8, 45),
    "entry_scans": [dt.time(9, 30), dt.time(10, 30), dt.time(11, 30), dt.time(12, 30)],
    "overnight_extend": dt.time(13, 45),
    "force_flat": dt.time(14, 30),
    "macro_entry": dt.time(14, 45),
    "eod_summary": dt.time(15, 15),
}

# An entrypoint that runs this close to the bell (e.g. a 12:00 CT early close on Christmas Eve)
# flattens instead of doing its normal job -- the 14:30 CT force-flat would run after the close.
EARLY_CLOSE_GUARD_MIN = 45


def regular_hours(df: pd.DataFrame) -> pd.DataFrame:
    """Keep only regular-session bars (09:30-16:00 ET) and add a `session` column (the ET date).

    Alpaca's minute bars include pre-market and after-hours trades (only its daily bars exclude
    them), so without this filter "the first 30 minutes of the day" is 4:00-4:30am ET, not the
    opening range. Grouping by the ET date also fixes the UTC-date grouping, which puts the
    20:00-24:00 ET after-hours bars into the next day.
    """
    out = df.copy()
    ts_et = pd.to_datetime(out["timestamp"], utc=True).dt.tz_convert(EXCHANGE_TZ)
    t = ts_et.dt.time
    mask = (t >= SESSION_OPEN) & (t < SESSION_CLOSE)
    out = out[mask].copy()
    out["session"] = ts_et[mask].dt.date
    return out.sort_values("timestamp").reset_index(drop=True)


def _orb_cutoff(session: dt.date) -> pd.Timestamp:
    open_et = pd.Timestamp(dt.datetime.combine(session, SESSION_OPEN), tz=EXCHANGE_TZ)
    return (open_et + pd.Timedelta(minutes=ORB_WINDOW_MIN)).tz_convert("UTC")


def orb_volume_by_session(df_rth: pd.DataFrame) -> pd.Series:
    """Opening-range volume (bars starting before 10:00 ET) for every session in df_rth."""
    ts = pd.to_datetime(df_rth["timestamp"], utc=True)
    cutoffs = df_rth["session"].map(_orb_cutoff)
    in_orb = ts < cutoffs
    return df_rth[in_orb].groupby("session")["volume"].sum()


EMPTY_SIGNAL = {"direction": None, "rvol": None, "or_high": None, "or_low": None,
                "vwap": None, "latest_price": None}


def compute_signal(df_rth: pd.DataFrame) -> dict:
    """Today's ORB + RVOL + VWAP signal for one underlying.

    df_rth: output of regular_hours() -- intraday bars (any size that divides 30 minutes), oldest
            first, covering today up to "now" plus at least RVOL_LOOKBACK_DAYS earlier sessions.
            "Today" is the last session in the frame.
    Returns: direction ("bull" | "bear" | None), rvol, or_high, or_low, vwap, latest_price.
    """
    if df_rth.empty:
        return dict(EMPTY_SIGNAL)

    today = df_rth["session"].iloc[-1]
    df_today = df_rth[df_rth["session"] == today]
    ts_today = pd.to_datetime(df_today["timestamp"], utc=True)
    cutoff = _orb_cutoff(today)

    orb_bars = df_today[ts_today < cutoff]
    # the opening range isn't complete until a bar starting at/after 10:00 ET exists
    if orb_bars.empty or not (ts_today >= cutoff).any():
        return dict(EMPTY_SIGNAL)

    or_high = float(orb_bars["high"].max())
    or_low = float(orb_bars["low"].min())

    orb_vols = orb_volume_by_session(df_rth)
    history = orb_vols[orb_vols.index < today].iloc[-RVOL_LOOKBACK_DAYS:]
    avg = float(history.mean()) if len(history) else 0.0
    rvol = float(orb_vols.get(today, 0.0)) / avg if avg > 0 else None

    cum_vol = df_today["volume"].cumsum()
    cum_pv = (df_today["close"] * df_today["volume"]).cumsum()
    vwap = float(cum_pv.iloc[-1] / cum_vol.iloc[-1]) if cum_vol.iloc[-1] > 0 else float("nan")
    latest_price = float(df_today["close"].iloc[-1])

    direction = None
    if rvol is not None and rvol >= RVOL_THRESHOLD:
        if latest_price > or_high and latest_price > vwap:
            direction = "bull"
        elif latest_price < or_low and latest_price < vwap:
            direction = "bear"

    return {"direction": direction, "rvol": rvol, "or_high": or_high, "or_low": or_low,
            "vwap": vwap, "latest_price": latest_price}


def scan_universe(bars_by_underlying: dict[str, pd.DataFrame]) -> dict:
    """Pick today's trade: the highest-RVOL sector *among those with a breakout signal*.

    bars_by_underlying: underlying ticker -> regular_hours() frame (see compute_signal).
    Returns the winning signal dict plus `underlying` and `symbol` (the ETF to buy), and always
    `all_sectors` ({underlying: signal}) so every scan can be shown on the dashboard. When nothing
    fires: {"direction": None, "underlying": None, "symbol": None, "all_sectors": {...}}.
    """
    all_sectors: dict = {}
    best: dict | None = None
    for underlying, df in bars_by_underlying.items():
        if underlying not in ETF_UNIVERSE:
            continue
        sig = compute_signal(df)
        all_sectors[underlying] = sig
        if sig["direction"] is None:
            continue
        if best is None or sig["rvol"] > best["rvol"]:
            best = {**sig, "underlying": underlying,
                    "symbol": ETF_UNIVERSE[underlying][sig["direction"]]}
    result = best or {**EMPTY_SIGNAL, "underlying": None, "symbol": None}
    result["all_sectors"] = all_sectors
    return result


def macro_direction(prior_closes: list[float], current_price: float) -> str | None:
    """Macro-carry direction: QQQ now vs. the SMA of its last MACRO_TREND_WINDOW daily closes.

    prior_closes: completed daily closes, oldest first, NOT including today.
    current_price: QQQ's price at the 14:45 CT macro entry (stands in for today's close).
    """
    if len(prior_closes) < MACRO_TREND_WINDOW:
        return None
    sma = sum(prior_closes[-MACRO_TREND_WINDOW:]) / MACRO_TREND_WINDOW
    if current_price > sma:
        return "bull"
    if current_price < sma:
        return "bear"
    return None

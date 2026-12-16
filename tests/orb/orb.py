import datetime as dt
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

from src.data.market_data import get_bars
from src.data.economic_calendar import EVENTS
from src.strategy import orb

# Backtest of the multi-sector leveraged-ETF Opening Range Breakout (src/strategy/orb.py), on
# 15-minute regular-hours bars. Run it with `python -m tests.orb.orb` (or "ORB: backtest" in VS Code).
#
# The LIVE schedule is the truth here, not the original LeveragedETFOrb backtest. Every live job
# (America/Chicago cron, see orb.SCHEDULE_CT) is mapped onto the 15-minute bar it would see:
#
#   CT     ET     job                  what the backtest does
#   08:45  09:45  overnight_exit       overnight legs sell at the CLOSE of the 09:30 ET bar
#   09:30  10:30  entry scan #1        signal from bars that have CLOSED by 10:30 (start < 10:30),
#   10:30  11:30  entry scan #2          buy at the OPEN of the bar starting at the scan time
#   11:30  12:30  entry scan #3          (a stand-in for the market-order fill)
#   12:30  13:30  entry scan #4
#   13:45  14:45  overnight_extend     close of the 14:30 ET bar (the bar ending 14:45): up >= 1.5%
#                                        -> "orb-ext", trail widens to 5%, held overnight
#   14:30  15:30  force_flat           any plain "orb" position sells at the OPEN of the 15:30 bar
#   14:45  15:45  macro_entry          session before an NFP/CPI/FOMC date: buy TQQQ/SQQQ at the
#                                        OPEN of the 15:45 bar, 5% trail, sold like overnight_exit
#
# Early-close sessions (no 15:45 bar, e.g. a 13:00 ET close): like the live early-close guard,
# the first entry scan within EARLY_CLOSE_GUARD_MIN (45) of the close flattens instead of buying
# (13:00 close -> the 12:30 ET scan sells at that bar's open), and there's no extension or macro
# entry that day.
#
# An "orb" trade that gets extended is booked ENTIRELY to the "orb-ext" leg (entry to overnight
# exit), so "orb" holds only the trades that were flat by 15:30 -- the extension picks the
# winners out of it by construction.
#
# Alpaca bar timestamps are bar START times, so "the bar starting 10:30" is 10:30-10:45 ET.
#
# Known limitations (read before trusting the numbers):
#   - Bar ordering: a 15-minute bar doesn't say whether its high or its low came first. The stop is
#     checked BEFORE the high-water mark is raised with the same bar's high (conservative: a bar
#     can stop you out but can't first lift the stop and then stop you out at the higher level).
#   - Fills: entries/exits fill exactly at a bar's open or at the stop price. Real trailing stops
#     fill at the next trade below the stop, and a gap through the stop fills at the open -- that
#     part IS modeled (a gap loses more than the trail; the loss is never floored).
#   - Costs: 0.1% per side on every entry and exit (the original author's assumption for 3x ETFs;
#     src/backtest/costs.py uses 0.05% for single stocks).
#   - Each trade is booked on the session it EXITS (no mark-to-market of overnight positions).
#   - The account-level 15% drawdown kill switch is not simulated (live it needs a human to clear).
#   - FOMC is announced at 2pm ET, but the macro leg sells at ~09:45 ET that morning -- before the
#     decision. That mirrors the original backtest on purpose (James decided to keep it and flag
#     it to Greg), so the FOMC part of the macro leg is really "carry into FOMC morning".

INTERVAL = "15m"
DATA_START = dt.date(2020, 8, 3)        # first full week of Alpaca's IEX intraday history
UNDERLYINGS = list(orb.ETF_UNIVERSE)    # QQQ, XLK, XLF, SOXX
LEGS = ["orb", "orb-ext", "orb-macro"]

COST_PER_SIDE = 0.001                   # 0.1% per side
RVOL_GRID = [1.5, 2.0, 2.5, 3.0, 4.0]   # in-sample sweep; the live value is orb.RVOL_THRESHOLD
TRAIN_SESSIONS = 252                    # walk-forward: ~1 year of sessions to pick the threshold...
STEP_SESSIONS = 21                      # ...then trade the next ~month with it
TRADING_DAYS = 252                      # Sharpe annualization (one return per session)
ETF_EXPENSE_RATIO = 0.0095              # synthetic ETFs only: ~0.95%/yr fee drag of these funds

RESULTS_PATH = Path(__file__).resolve().parents[2] / "data" / "orb" / "backtest_results.json"

# --- the schedule, as 15-minute bar "slots" (slot 0 = the 09:30 ET bar, slot 25 = 15:45 ET) ---
BAR_MIN = 15
N_SLOTS = 26
_OPEN_MIN = orb.SESSION_OPEN.hour * 60 + orb.SESSION_OPEN.minute


def _ct_to_slot(t_ct: dt.time) -> int:
    """The slot whose bar STARTS at this CT time (ET = CT + 1 hour)."""
    et_minutes = (t_ct.hour + 1) * 60 + t_ct.minute
    return (et_minutes - _OPEN_MIN) // BAR_MIN


_SCHED: dict = orb.SCHEDULE_CT   # mixed dict[str, time | list[time]]; plain dict keeps type checkers quiet
OR_SLOTS = orb.ORB_WINDOW_MIN // BAR_MIN                                      # 2 (09:30, 09:45)
SCAN_SLOTS = [_ct_to_slot(t) for t in _SCHED["entry_scans"]]         # [4, 8, 12, 16]
EXTEND_CHECK_SLOT = _ct_to_slot(_SCHED["overnight_extend"]) - 1      # 20: bar ending 14:45
FORCE_FLAT_SLOT = _ct_to_slot(_SCHED["force_flat"])                  # 24: 15:30 open
MACRO_SLOT = _ct_to_slot(_SCHED["macro_entry"])                      # 25: 15:45 open
MACRO_PRICE_SLOT = MACRO_SLOT - 1                                             # 24: QQQ close at 15:45
OVERNIGHT_EXIT_SLOT = _ct_to_slot(_SCHED["overnight_exit"]) - 1      # 0: bar ending 09:45


# ============================================================================
# Data
# ============================================================================

def load_rth_bars(symbols: list[str], start: dt.date = DATA_START, end: dt.date | None = None) -> dict:
    """15-minute bars per symbol, regular hours only (orb.regular_hours adds the `session` column)."""
    end = end or dt.date.today() + dt.timedelta(days=1)
    out = {}
    for sym in symbols:
        print(f"  fetching {sym} {INTERVAL} {start} -> {end} ...")
        out[sym] = orb.regular_hours(get_bars(sym, start, end, interval=INTERVAL))
    return out


def to_panel(df_rth: pd.DataFrame, sessions: list) -> dict:
    """One symbol's bars as (n_sessions, 26) arrays of open/high/low/close/volume, NaN where a bar
    is missing. Fixed-size arrays make "the bar starting 15:30 on session i" a plain index lookup,
    which is what keeps the simulation (and 200 permutations of it) fast."""
    n = len(sessions)
    panel = {k: np.full((n, N_SLOTS), np.nan) for k in ("open", "high", "low", "close", "volume")}
    ts_et = pd.to_datetime(df_rth["timestamp"], utc=True).dt.tz_convert(orb.EXCHANGE_TZ)
    minutes = (ts_et.dt.hour * 60 + ts_et.dt.minute - _OPEN_MIN).to_numpy()
    slot = minutes // BAR_MIN
    row = pd.Index(sessions).get_indexer(df_rth["session"])
    keep = (minutes % BAR_MIN == 0) & (slot >= 0) & (slot < N_SLOTS) & (row >= 0)
    for k in panel:
        panel[k][row[keep], slot[keep]] = df_rth[k].to_numpy(dtype=float)[keep]
    return panel


# ============================================================================
# Signals (vectorized copy of orb.compute_signal / orb.scan_universe -- see the unit test that
# proves they agree, tests/unit/test_orb_backtest.py)
# ============================================================================

def _ffill_rows(a: np.ndarray) -> np.ndarray:
    """Forward-fill NaNs along each row (so column k = last known value at or before slot k)."""
    idx = np.where(np.isfinite(a), np.arange(a.shape[1]), 0)
    np.maximum.accumulate(idx, axis=1, out=idx)
    return a[np.arange(a.shape[0])[:, None], idx]


def sector_signals(und: dict) -> dict:
    """Threshold-free signal pieces for every (session, scan, underlying).

    Returns rvol (n, U) plus, per scan, direction codes (+1 bull / -1 bear / 0) that ignore the
    RVOL threshold, so a threshold sweep is just a comparison instead of a re-computation.
    """
    n = next(iter(und.values()))["close"].shape[0]
    U, S = len(UNDERLYINGS), len(SCAN_SLOTS)
    rvol = np.full((n, U), np.nan)
    direction = np.zeros((S, n, U), dtype=int)
    fields = {f: np.full((S, n, U), np.nan) for f in ("or_high", "or_low", "vwap", "latest_price")}

    for ui, u in enumerate(UNDERLYINGS):
        p = und[u]
        exists = np.isfinite(p["close"])
        vol = np.where(exists, p["volume"], 0.0)
        has_or = exists[:, :OR_SLOTS].any(axis=1)

        # RVOL = today's opening-range volume / mean of the previous (up to) 20 sessions' -- only
        # sessions that HAVE opening-range bars count, exactly like orb.orb_volume_by_session
        orvol = np.where(has_or, vol[:, :OR_SLOTS].sum(axis=1), np.nan)
        history: list[float] = []
        for s in range(n):
            if has_or[s]:
                window = history[-orb.RVOL_LOOKBACK_DAYS:]
                avg = float(np.mean(window)) if window else 0.0
                if avg > 0:
                    rvol[s, ui] = orvol[s] / avg
                history.append(float(orvol[s]))

        or_high = np.where(exists[:, :OR_SLOTS], p["high"][:, :OR_SLOTS], -np.inf).max(axis=1)
        or_low = np.where(exists[:, :OR_SLOTS], p["low"][:, :OR_SLOTS], np.inf).min(axis=1)
        # session VWAP from close*volume, summed bar by bar like compute_signal's cumsum
        cum_v = np.cumsum(vol, axis=1)
        cum_pv = np.cumsum(np.where(exists, p["close"] * p["volume"], 0.0), axis=1)
        latest = _ffill_rows(p["close"])
        post_or = np.cumsum(exists[:, OR_SLOTS:], axis=1)   # bars starting at/after 10:00 so far

        for si, k in enumerate(SCAN_SLOTS):
            # bars that have CLOSED by the scan time = slots < k
            ready = has_or & (post_or[:, k - 1 - OR_SLOTS] > 0)
            last_px = latest[:, k - 1]
            with np.errstate(invalid="ignore", divide="ignore"):
                vwap = np.where(cum_v[:, k - 1] > 0, cum_pv[:, k - 1] / cum_v[:, k - 1], np.nan)
            bull = ready & (last_px > or_high) & (last_px > vwap)
            bear = ready & ~bull & (last_px < or_low) & (last_px < vwap)
            direction[si, :, ui] = np.where(bull, 1, np.where(bear, -1, 0))
            fields["or_high"][si, :, ui] = np.where(ready, or_high, np.nan)
            fields["or_low"][si, :, ui] = np.where(ready, or_low, np.nan)
            fields["vwap"][si, :, ui] = np.where(ready, vwap, np.nan)
            fields["latest_price"][si, :, ui] = np.where(ready, last_px, np.nan)

    return {"rvol": rvol, "direction": direction, **fields}


def choose_entries(prep: dict, rvol_threshold: float) -> list[list]:
    """ETF to buy at each (session, scan), or None -- orb.scan_universe's rule: the highest RVOL
    among sectors that actually broke out (ties go to the first sector in ETF_UNIVERSE order)."""
    sig = prep["signals"]
    rvol = sig["rvol"]
    out = []
    picks = []
    for si in range(len(SCAN_SLOTS)):
        d = sig["direction"][si]
        with np.errstate(invalid="ignore"):
            ok = (d != 0) & (rvol >= rvol_threshold)
        score = np.where(ok, rvol, -np.inf)
        best = score.argmax(axis=1)
        picks.append((ok.any(axis=1), best, d[np.arange(len(best)), best]))
    for s in range(rvol.shape[0]):
        row = []
        for has, best, dcode in picks:
            if has[s]:
                pair = orb.ETF_UNIVERSE[UNDERLYINGS[best[s]]]
                row.append(pair["bull"] if dcode[s] > 0 else pair["bear"])
            else:
                row.append(None)
        out.append(row)
    return out


def macro_plan(sessions: list, early: np.ndarray, qqq: dict, daily_close: np.ndarray) -> list:
    """TQQQ / SQQQ / None per session: the macro carry bought at 15:45 ET on the session before an
    NFP/CPI/FOMC date (the next session in the data), direction from orb.macro_direction."""
    plan: list = [None] * len(sessions)
    for s in range(len(sessions) - 1):
        if early[s] or sessions[s + 1] not in EVENTS:
            continue
        price = qqq["close"][s, MACRO_PRICE_SLOT]
        if not np.isfinite(price):
            continue
        prior = [float(x) for x in daily_close[max(0, s - orb.MACRO_TREND_WINDOW):s] if np.isfinite(x)]
        direction = orb.macro_direction(prior, float(price))
        if direction is not None:
            plan[s] = orb.MACRO_PAIR[direction]
    return plan


def early_close_guard(last_slot: int) -> int | None:
    """On an early-close day, the first entry scan within EARLY_CLOSE_GUARD_MIN of the close flattens
    instead of trading (live: common.early_close_flatten). E.g. a 13:00 ET close -> the 12:30 ET
    scan flattens; the 14:30 CT force-flat, extension check and macro entry never run."""
    session_end = last_slot + 1
    for k in SCAN_SLOTS:
        if (session_end - k) * BAR_MIN <= orb.EARLY_CLOSE_GUARD_MIN:
            return k
    return None


def prepare(und_rth: dict, etf_rth: dict) -> dict:
    """Everything the simulation needs that doesn't depend on the RVOL threshold."""
    ref = und_rth[orb.MACRO_UNDERLYING]
    sessions = sorted(ref["session"].unique())
    und = {u: to_panel(und_rth[u], sessions) for u in UNDERLYINGS}
    etf = {sym: to_panel(etf_rth[sym], sessions) for sym in orb.ALL_ETF_SYMBOLS}

    # session length from QQQ (the most liquid): a session with no 15:45 bar is an early close
    qqq_exists = np.isfinite(und[orb.MACRO_UNDERLYING]["close"])
    last_slot = np.where(qqq_exists.any(axis=1), N_SLOTS - 1 - np.argmax(qqq_exists[:, ::-1], axis=1), -1)
    early = last_slot < N_SLOTS - 1
    guard = [early_close_guard(int(ls)) if e else None for ls, e in zip(last_slot, early)]

    # daily QQQ close = last regular-hours 15m close of each session (same data source as everything else)
    daily_close = _ffill_rows(und[orb.MACRO_UNDERLYING]["close"])[:, -1]

    return {
        "sessions": sessions, "und": und, "etf": etf, "last_slot": last_slot, "early": early,
        "guard_slot": guard, "daily_close": daily_close,
        "signals": sector_signals(und),
        "macro": macro_plan(sessions, early, und[orb.MACRO_UNDERLYING], daily_close),
    }


# ============================================================================
# Simulation
# ============================================================================

def _bar_stop(pos: dict, o: float, h: float, l: float) -> tuple[float, str] | None:
    """One bar of a trailing stop. Stop is checked BEFORE the bar's high raises the high-water
    mark -- a 15m bar can't tell us whether its high or low came first, so assume the worst."""
    if not np.isfinite(o):
        return None                                   # missing bar: nothing to check
    stop = pos["hwm"] * (1 - pos["trail"])
    if o <= stop:
        return o, "stop_gap"                          # gapped through the stop: fill at the open
    if l <= stop:
        return stop, "stop"
    pos["hwm"] = max(pos["hwm"], h)
    return None


def _open_or_fallback(p: dict, s: int, j: int, last: int) -> float:
    """Open of slot j, or the next bar's open if that bar is missing, or the last known close."""
    for k in range(j, last + 1):
        if np.isfinite(p["open"][s, k]):
            return float(p["open"][s, k])
    closes = p["close"][s, : j + 1]
    closes = closes[np.isfinite(closes)]
    return float(closes[-1]) if len(closes) else float("nan")


def _last_close(p: dict, s: int) -> float:
    closes = p["close"][s][np.isfinite(p["close"][s])]
    return float(closes[-1]) if len(closes) else float("nan")


def _close(trades: list, pos: dict, s: int, price: float, reason: str) -> None:
    trades.append({
        "leg": pos["leg"], "symbol": pos["symbol"], "entry_session": pos["entry_session"],
        "exit_session": s, "entry_price": pos["entry"], "exit_price": price, "reason": reason,
        "net": price / pos["entry"] - 1 - 2 * COST_PER_SIDE,
    })


def simulate(prep: dict, entries: list[list]) -> list[dict]:
    """Walk every session bar by bar and return the list of closed trades.

    entries[s][i]: ETF to buy at scan i of session s (or None), from choose_entries().
    prep["macro"][s]: TQQQ/SQQQ/None for the macro carry, from macro_plan().
    One intraday position at a time; after a stop-out a later scan can re-enter (live does too).
    An extended intraday trade and a macro carry can overlap overnight (that's the 50% cap).
    """
    etf, n = prep["etf"], len(prep["sessions"])
    scan_index = {k: i for i, k in enumerate(SCAN_SLOTS)}
    trades: list[dict] = []
    carry: list[dict] = []                            # positions held into this session's open

    for s in range(n):
        last, early, guard = int(prep["last_slot"][s]), bool(prep["early"][s]), prep["guard_slot"][s]
        if last < 0:
            continue                                  # no bars at all this session

        # 08:45 CT overnight exit: 5% trail checked against the gap first, else sell at the
        # close of the 09:30 ET bar. A gap below the stop sells at the open -- the loss is NOT
        # capped at 5% (the original backtest floored it there, which flattered the result)
        still_carried = []
        for pos in carry:
            p = etf[pos["symbol"]]
            valid = np.flatnonzero(np.isfinite(p["open"][s]))
            if len(valid) == 0:
                still_carried.append(pos)             # ETF has no bars today: keep holding
                continue
            f = max(valid[0], OVERNIGHT_EXIT_SLOT)    # the 09:30 bar (or the first one that exists)
            o, l, c = p["open"][s, f], p["low"][s, f], p["close"][s, f]
            stop = pos["hwm"] * (1 - pos["trail"])
            if o <= stop:
                _close(trades, pos, s, float(o), "overnight_gap_stop")
            elif l <= stop:
                _close(trades, pos, s, stop, "overnight_stop")
            else:
                _close(trades, pos, s, float(c), "overnight_exit")
        carry = still_carried

        pos = None                                    # today's intraday ("orb") position
        macro = None
        for j in range(last + 1):
            if j in scan_index:
                if early and guard is not None and j >= guard:
                    if pos is not None:               # early-close guard: flatten, don't trade
                        _close(trades, pos, s, _open_or_fallback(etf[pos["symbol"]], s, j, last), "early_close_flatten")
                        pos = None
                elif pos is None:
                    sym = entries[s][scan_index[j]]
                    if sym is not None and np.isfinite(etf[sym]["open"][s, j]):
                        o = float(etf[sym]["open"][s, j])
                        pos = {"symbol": sym, "leg": "orb", "entry": o, "hwm": o,
                               "trail": orb.TRAILING_STOP_PCT, "entry_session": s}

            if pos is not None and pos["leg"] == "orb" and j == FORCE_FLAT_SLOT:
                _close(trades, pos, s, _open_or_fallback(etf[pos["symbol"]], s, j, last), "force_flat")
                pos = None

            if j == MACRO_SLOT and not early and prep["macro"][s] is not None:
                sym = prep["macro"][s]
                same_held = pos is not None and pos["leg"] == "orb-ext" and pos["symbol"] == sym
                if not same_held and np.isfinite(etf[sym]["open"][s, j]):
                    o = float(etf[sym]["open"][s, j])
                    macro = {"symbol": sym, "leg": "orb-macro", "entry": o, "hwm": o,
                             "trail": orb.OVERNIGHT_STOP_PCT, "entry_session": s}

            # this bar's trailing-stop check, for whatever is open (the entry bar included: a
            # position bought at this bar's open is exposed to the rest of the bar)
            for kind in ("pos", "macro"):
                held = pos if kind == "pos" else macro
                if held is None:
                    continue
                p = etf[held["symbol"]]
                hit = _bar_stop(held, p["open"][s, j], p["high"][s, j], p["low"][s, j])
                if hit is not None:
                    _close(trades, held, s, hit[0], hit[1])
                    if kind == "pos":
                        pos = None
                    else:
                        macro = None

            # 13:45 CT extension check on the close of the bar ending 14:45 ET
            if pos is not None and pos["leg"] == "orb" and j == EXTEND_CHECK_SLOT and not early:
                c = etf[pos["symbol"]]["close"][s, j]
                if np.isfinite(c) and c / pos["entry"] - 1 >= orb.EXTEND_PROFIT_MIN:
                    pos["leg"] = "orb-ext"
                    pos["trail"] = orb.OVERNIGHT_STOP_PCT

        if pos is not None:
            if pos["leg"] == "orb-ext":
                carry.append(pos)
            else:                                     # only reachable through missing bars
                _close(trades, pos, s, _last_close(etf[pos["symbol"]], s), "session_end")
        if macro is not None:
            carry.append(macro)

    for pos in carry:                                 # end of data: mark out at the last close
        _close(trades, pos, n - 1, _last_close(etf[pos["symbol"]], n - 1), "end_of_data")
    return trades


def daily_returns(trades: list[dict], n: int) -> dict:
    """Per-leg and combined per-session returns. Every position is TARGET_ALLOCATION_PCT (25%) of
    equity, so a trade's contribution is 0.25 * its net return, booked on its exit session."""
    daily = {leg: np.zeros(n) for leg in LEGS}
    for t in trades:
        daily[t["leg"]][t["exit_session"]] += orb.TARGET_ALLOCATION_PCT * t["net"]
    daily["combined"] = sum(daily[leg] for leg in LEGS)
    return daily


def run_strategy(prep: dict, rvol_threshold: float = orb.RVOL_THRESHOLD) -> dict:
    trades = simulate(prep, choose_entries(prep, rvol_threshold))
    return {"rvol_threshold": rvol_threshold, "trades": trades,
            "daily": daily_returns(trades, len(prep["sessions"]))}


# ============================================================================
# Metrics, optimization, walk-forward, significance
# ============================================================================

def profit_factor(nets) -> float:
    nets = np.asarray(nets, dtype=float)
    gross_win, gross_loss = nets[nets > 0].sum(), -nets[nets < 0].sum()
    if gross_loss > 0:
        return float(gross_win / gross_loss)
    return float("inf") if gross_win > 0 else float("nan")


def metrics(daily: np.ndarray, nets) -> dict:
    """sharpe: annualized over EVERY session (flat days count as 0, unlike the original backtest,
    which only used days with a trade and so overstated it). profit_factor / win_rate: per trade.
    max_drawdown: largest peak-to-trough fall of compounded equity, as a positive fraction."""
    daily = np.asarray(daily, dtype=float)
    nets = np.asarray(nets, dtype=float)
    sd = daily.std(ddof=1) if len(daily) > 1 else 0.0
    equity = np.cumprod(1 + daily) if len(daily) else np.array([1.0])
    peak = np.maximum.accumulate(equity)
    return {
        "sharpe": float(daily.mean() / sd * math.sqrt(TRADING_DAYS)) if sd > 0 else float("nan"),
        "profit_factor": profit_factor(nets),
        "total_return": float(equity[-1] - 1),
        "max_drawdown": float((1 - equity / peak).max()),
        "n_trades": int(len(nets)),
        "win_rate": float((nets > 0).mean()) if len(nets) else float("nan"),
    }


def leg_metrics(result: dict) -> dict:
    out = {}
    for leg in LEGS:
        nets = [t["net"] for t in result["trades"] if t["leg"] == leg]
        out[leg] = metrics(result["daily"][leg], nets)
    out["combined"] = metrics(result["daily"]["combined"], [t["net"] for t in result["trades"]])
    return out


def sweep_thresholds(prep: dict, grid: list[float] = RVOL_GRID) -> dict:
    return {thr: run_strategy(prep, thr) for thr in grid}


def optimize_threshold(prep: dict, grid: list[float] = RVOL_GRID, results: dict | None = None):
    """In-sample: the RVOL threshold with the best combined profit factor on the whole data set."""
    results = results or sweep_thresholds(prep, grid)
    best_thr, best_pf = None, -np.inf
    for thr, res in results.items():
        pf = profit_factor([t["net"] for t in res["trades"]])
        if pf > best_pf:                              # NaN (no trades) never wins
            best_thr, best_pf = thr, pf
    return best_thr, best_pf


def _nets_between(trades: list[dict], lo: int, hi: int) -> list[float]:
    return [t["net"] for t in trades if lo <= t["exit_session"] < hi]


def walkforward(results: dict, n: int, train: int = TRAIN_SESSIONS, step: int = STEP_SESSIONS) -> dict:
    """Every `step` sessions, pick the threshold with the best profit factor over the previous
    `train` sessions, then take that threshold's trades for the next `step` sessions. Like
    walkforward_sma, each candidate is simulated once over the full history and sliced, so
    position state at a window boundary comes from that candidate's own run."""
    wf_daily = np.zeros(n)
    wf_nets: list[float] = []
    picks = []
    for start in range(train, n, step):
        end = min(start + step, n)
        best_thr, best_pf = orb.RVOL_THRESHOLD, -np.inf  # nothing traded in the window -> live value
        for thr, res in results.items():
            pf = profit_factor(_nets_between(res["trades"], start - train, start))
            if pf > best_pf:
                best_thr, best_pf = thr, pf
        res = results[best_thr]
        wf_daily[start:end] = res["daily"]["combined"][start:end]
        wf_nets += _nets_between(res["trades"], start, end)
        picks.append((start, best_thr))
    return {"daily": wf_daily[train:], "nets": wf_nets, "picks": picks, "start": train}


def t_test_one_sided(x) -> tuple[float, float]:
    """One-sample t-test of mean > 0. scipy isn't installed, so the p-value uses the normal
    approximation to Student's t (0.5 * erfc(t / sqrt 2)) -- with ~1,500 sessions the two differ
    in the 4th decimal place, far below anything that changes a conclusion."""
    x = np.asarray(x, dtype=float)
    if len(x) < 2 or x.std(ddof=1) == 0:
        return float("nan"), float("nan")
    t = x.mean() / (x.std(ddof=1) / math.sqrt(len(x)))
    return float(t), float(0.5 * math.erfc(t / math.sqrt(2)))


def bootstrap_sharpe_ci(x, n_boot: int = 10_000, seed: int = 42) -> tuple[float, float]:
    """95% interval of the annualized Sharpe from resampling sessions with replacement."""
    x = np.asarray(x, dtype=float)
    if len(x) < 10:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    sharpes = []
    for chunk in range(0, n_boot, 1000):
        sample = x[rng.integers(0, len(x), size=(min(1000, n_boot - chunk), len(x)))]
        sd = sample.std(axis=1, ddof=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            sharpes.append(np.where(sd > 0, sample.mean(axis=1) / sd * math.sqrt(TRADING_DAYS), np.nan))
    lo, hi = np.nanpercentile(np.concatenate(sharpes), [2.5, 97.5])
    return float(lo), float(hi)


# ============================================================================
# Synthetic ETFs + permutation support (used by the MCPT scripts)
# ============================================================================

def synthetic_etf_bars(und_rth: pd.DataFrame, leverage: float) -> pd.DataFrame:
    """A daily-reset leveraged ETF built from its underlying's bars.

    Real 3x ETFs reset every close: during a session the fund moves `leverage` x the underlying's
    move since the PREVIOUS CLOSE (that includes the overnight gap), and the daily resets are what
    create volatility decay. Each bar's open/high/low/close maps through that same formula; for a
    bear (-3x) fund the underlying's LOW becomes the fund's HIGH and vice versa. A ~0.95%/yr
    expense ratio is charged at each reset. Starts at 100.
    """
    df = und_rth.sort_values("timestamp").reset_index(drop=True)
    sess = df["session"]
    first_open = df.groupby("session")["open"].transform("first")
    last_close = df.groupby("session")["close"].last()
    anchor_by_session = last_close.shift(1)
    anchor_by_session.iloc[0] = df["open"].iloc[0]
    anchor = sess.map(anchor_by_session).astype(float).fillna(first_open)

    def lev(price):
        return np.maximum(1 + leverage * (price / anchor - 1), 0.01)  # a fund can't go below 0

    # the fund's value at each reset: compounding of every full session's leveraged move
    session_factor = np.maximum(1 + leverage * (last_close / anchor_by_session - 1), 0.01)
    session_factor *= 1 - ETF_EXPENSE_RATIO / TRADING_DAYS
    fund_anchor = 100 * session_factor.cumprod().shift(1).fillna(1.0)
    fa = sess.map(fund_anchor).astype(float)

    o, h, l, c = (fa * lev(df[k]) for k in ("open", "high", "low", "close"))
    if leverage < 0:
        h, l = l, h
    return pd.DataFrame({"timestamp": df["timestamp"], "open": o, "high": h, "low": l, "close": c,
                         "volume": df["volume"], "session": sess})


def synthetic_etfs(und_rth: dict) -> dict:
    """All 8 ETFs as +3x (bull) / -3x (bear) of their underlying."""
    out = {}
    for u, pair in orb.ETF_UNIVERSE.items():
        out[pair["bull"]] = synthetic_etf_bars(und_rth[u], 3.0)
        out[pair["bear"]] = synthetic_etf_bars(und_rth[u], -3.0)
    return out


def align_underlyings(und_rth: dict) -> tuple[dict, pd.Series, dict]:
    """Inner-join the 4 underlyings on timestamp so bar_permute.get_permutation can shuffle them
    jointly (it requires an identical index). Returns ({u: OHLCV frame indexed by timestamp},
    session per timestamp, {u: bars dropped}) -- the drop count is printed so it isn't hidden."""
    common = pd.Index(pd.to_datetime(und_rth[UNDERLYINGS[0]]["timestamp"], utc=True))
    for u in UNDERLYINGS[1:]:
        common = common.intersection(pd.Index(pd.to_datetime(und_rth[u]["timestamp"], utc=True)))
    common = common.sort_values()
    aligned, dropped = {}, {}
    for u in UNDERLYINGS:
        df = und_rth[u].assign(timestamp=pd.to_datetime(und_rth[u]["timestamp"], utc=True)).set_index("timestamp")
        dropped[u] = int(len(df) - len(common))
        aligned[u] = df.loc[common, ["open", "high", "low", "close", "volume"]].astype(float)
    session = und_rth[UNDERLYINGS[0]].assign(
        timestamp=pd.to_datetime(und_rth[UNDERLYINGS[0]]["timestamp"], utc=True)
    ).set_index("timestamp").loc[common, "session"]
    return aligned, session, dropped


def frames_from_aligned(aligned: dict | list, session: pd.Series) -> dict:
    """Back to the {underlying: regular_hours()-style frame} shape prepare() expects."""
    frames = aligned if isinstance(aligned, list) else [aligned[u] for u in UNDERLYINGS]
    out = {}
    for u, df in zip(UNDERLYINGS, frames):
        f = df.copy()
        f.index.name = "timestamp"
        f = f.reset_index()
        f["session"] = session.to_numpy()
        out[u] = f
    return out


def first_bar_of_session(session: pd.Series, session_number: int) -> int:
    """Bar index where the `session_number`-th session (0-based) starts -- a permutation start_index."""
    uniq = pd.unique(session)
    return int(np.flatnonzero(session.to_numpy() == uniq[session_number])[0])


def tracking_report(und_rth: dict, etf_rth: dict) -> dict:
    """How well the synthetic +-3x ETFs (used by the MCPT scripts) track the real ones: correlation
    of 15m bar returns, and each one's annualized return over the same bars."""
    synth = synthetic_etfs(und_rth)
    report = {}
    for sym in orb.ALL_ETF_SYMBOLS:
        real = etf_rth[sym].set_index("timestamp")["close"]
        fake = synth[sym].set_index("timestamp")["close"]
        both = pd.concat([real.rename("real"), fake.rename("synthetic")], axis=1, join="inner").dropna()
        if len(both) < 3:
            continue
        r = both.pct_change().dropna()
        years = max(etf_rth[sym]["session"].nunique() / TRADING_DAYS, 1e-9)
        ann = (both.iloc[-1] / both.iloc[0]) ** (1 / years) - 1
        report[sym] = {"corr": float(r["real"].corr(r["synthetic"])),
                       "ann_return_real": float(ann["real"]), "ann_return_synthetic": float(ann["synthetic"])}
    return report


# ============================================================================
# Results file
# ============================================================================

def _jsonable(x):
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return float(x) if math.isfinite(x) else None   # NaN / inf aren't valid JSON
    return x


def save_results(key: str, payload: dict, path: Path | None = None) -> Path:
    """Merge one top-level key into data/orb/backtest_results.json, leaving the other keys alone."""
    path = Path(path or RESULTS_PATH)
    data = json.loads(path.read_text()) if path.exists() else {}
    data[key] = _jsonable(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    return path


def _fmt(m: dict) -> str:
    return (f"Sharpe {m['sharpe']:6.2f}  PF {m['profit_factor']:5.2f}  Return {m['total_return']:+8.2%}  "
            f"MaxDD {m['max_drawdown']:6.2%}  Trades {m['n_trades']:5d}  Win {m['win_rate']:6.1%}")


if __name__ == "__main__":
    print("Loading 15m bars (4 underlyings + 8 ETFs)...")
    und_rth = load_rth_bars(UNDERLYINGS)
    etf_rth = load_rth_bars(orb.ALL_ETF_SYMBOLS)
    prep = prepare(und_rth, etf_rth)
    sessions = prep["sessions"]
    n = len(sessions)
    print(f"{n} sessions, {sessions[0]} -> {sessions[-1]}, "
          f"{int(prep['early'].sum())} early-close sessions")

    results = sweep_thresholds(prep)
    live = results.get(orb.RVOL_THRESHOLD) or run_strategy(prep, orb.RVOL_THRESHOLD)
    live_legs = leg_metrics(live)

    print(f"\nLive rules (RVOL >= {orb.RVOL_THRESHOLD}):")
    for leg, m in live_legs.items():
        print(f"  {leg:10s} {_fmt(m)}")

    print("\nIn-sample RVOL sweep (combined):")
    for thr, res in results.items():
        print(f"  RVOL {thr:3.1f}  {_fmt(leg_metrics(res)['combined'])}")
    best_thr, best_pf = optimize_threshold(prep, results=results)
    print(f"In-sample best threshold: {best_thr} (PF {best_pf:.2f}) -- in-sample, so optimistic")

    wf = walkforward(results, n)
    wf_m = metrics(wf["daily"], wf["nets"])
    print(f"\nWalk-forward ({TRAIN_SESSIONS} train / {STEP_SESSIONS} step): {_fmt(wf_m)}")
    print(f"  thresholds picked: {pd.Series([t for _, t in wf['picks']]).value_counts().to_dict()}")

    qqq_r = pd.Series(prep["daily_close"]).pct_change().fillna(0).to_numpy()
    bh = metrics(qqq_r, [])
    print(f"\nQQQ buy & hold: Sharpe {bh['sharpe']:.2f}  Return {bh['total_return']:+.2%}  MaxDD {bh['max_drawdown']:.2%}")

    combined = live["daily"]["combined"]
    t_stat, t_p = t_test_one_sided(combined)
    ci_lo, ci_hi = bootstrap_sharpe_ci(combined)
    print(f"\nSignificance (combined, every session, live threshold):")
    print(f"  one-sample t-test (H1: mean > 0): t = {t_stat:.3f}, p = {t_p:.4f}"
          f"  ({'passed' if t_p < 0.05 else 'not passed'} at 5%)")
    print(f"  bootstrap Sharpe 95% CI (10,000 resamples): [{ci_lo:.2f}, {ci_hi:.2f}]")
    # (the original backtest's third test -- shuffling daily returns and comparing cumulative
    # return -- is dropped: a product doesn't change when you reorder it, so its p-value was
    # meaningless. The bar-permutation MCPT scripts are the real version of that test.)

    print("\nSynthetic +-3x ETF tracking (what the MCPT scripts trade instead of real ETFs):")
    for sym, tr in tracking_report(und_rth, etf_rth).items():
        print(f"  {sym:5s} corr {tr['corr']:.3f}   ann. return real {tr['ann_return_real']:+7.2%}"
              f"  synthetic {tr['ann_return_synthetic']:+7.2%}")
    synth_live = run_strategy(prepare(und_rth, synthetic_etfs(und_rth)), orb.RVOL_THRESHOLD)
    print(f"  strategy on synthetic ETFs: {_fmt(leg_metrics(synth_live)['combined'])}")

    path = save_results("backtest", {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "data_start": str(sessions[0]), "data_end": str(sessions[-1]), "interval": INTERVAL,
        "rvol_threshold": orb.RVOL_THRESHOLD,
        "legs": live_legs,
        "insample_best_threshold": best_thr,
        "walkforward": wf_m,
        "stats": {"t_test_p": t_p, "bootstrap_sharpe_ci95": [ci_lo, ci_hi]},
    })
    print(f"\nWrote 'backtest' to {path}")

    dates = pd.to_datetime(pd.Series(sessions))
    plt.style.use("dark_background")
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 9), sharex=True)
    for leg in LEGS + ["combined"]:
        ax1.plot(dates, np.cumprod(1 + live["daily"][leg]) - 1, label=leg, linewidth=2 if leg == "combined" else 1)
    ax1.plot(dates, np.cumprod(1 + qqq_r) - 1, label="QQQ buy & hold", color="gray")
    ax1.set_title(f"ORB legs at live RVOL {orb.RVOL_THRESHOLD} (25% per position)")
    ax1.set_ylabel("Cumulative Return")
    ax1.legend()
    ax2.plot(dates, np.cumprod(1 + results[best_thr]["daily"]["combined"]) - 1, label=f"In-sample (RVOL {best_thr})")
    ax2.plot(dates[wf["start"]:], np.cumprod(1 + wf["daily"]) - 1, label="Walk-forward")
    ax2.set_title("In-sample vs walk-forward (combined)")
    ax2.set_ylabel("Cumulative Return")
    ax2.legend()
    plt.tight_layout()
    plt.show()

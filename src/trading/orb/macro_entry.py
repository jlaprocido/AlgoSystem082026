import datetime as dt

import pandas as pd
from alpaca.trading.requests import GetCalendarRequest

from src.data import economic_calendar
from src.data.market_data import get_bars
from src.strategy import orb
from src.trading.orb import common

# Macro carry, 14:45 America/Chicago (15 min before the close). If the NEXT trading session has a
# scheduled NFP / FOMC / CPI release, buy TQQQ (QQQ above its 20-day SMA) or SQQQ (below) and
# hold it overnight on a 5% trailing stop; overnight_exit sells it at 08:45 CT. The bet is that
# the market drifts in its prevailing direction into a big release.
#
# This runs after force_flat (14:30), so the only other position it can overlap is an "orb-ext"
# extension -- MAX_TOTAL_EXPOSURE_PCT (50%) caps the two together.

LEG = "orb-macro"
CALENDAR_WARN_DAYS = 30


def _warn_if_calendar_running_out() -> None:
    """The macro dates are hardcoded (src/data/economic_calendar.py); warn once a day for the
    last 30 days before they run out, or the leg silently stops trading."""
    ends = economic_calendar.macro_calendar_ends()
    today = dt.date.today()
    if (ends - today).days >= CALENDAR_WARN_DAYS:
        return
    state = common.load_json(common.EOD_STATE_PATH, {})
    if state.get("macro_calendar_warned") == today.isoformat():
        return
    common.notify(f"macro calendar ends {ends} -- add next year's NFP/FOMC/CPI dates to "
                  f"src/data/economic_calendar.py or the macro leg stops trading.")
    state["macro_calendar_warned"] = today.isoformat()
    common.save_json(common.EOD_STATE_PATH, state)


def _is_early_close_today(trading_client) -> bool:
    today = dt.date.today()
    days = trading_client.get_calendar(GetCalendarRequest(start=today, end=today))
    # Alpaca's calendar close is exchange-local (ET); a normal session closes at 16:00
    return bool(days) and days[0].close.time() < orb.SESSION_CLOSE


def _next_session(trading_client) -> dt.date | None:
    tomorrow = dt.date.today() + dt.timedelta(days=1)
    days = trading_client.get_calendar(GetCalendarRequest(start=tomorrow, end=tomorrow + dt.timedelta(days=10)))
    return days[0].date if days else None


def _qqq_prior_closes() -> list[float]:
    """QQQ's completed daily closes, oldest first, excluding today."""
    today = dt.date.today()
    df = get_bars(orb.MACRO_UNDERLYING, today - dt.timedelta(days=45), today + dt.timedelta(days=1), interval="1d")
    session = pd.to_datetime(df["timestamp"], utc=True).dt.tz_convert(orb.EXCHANGE_TZ).dt.date
    return [float(c) for c in df.loc[session < today, "close"]]


def run() -> None:
    trading_client, data_client = common.clients()
    if not common.preflight(trading_client, "macro entry"):
        return
    _warn_if_calendar_running_out()
    if not common.check_drawdown(trading_client):
        return
    if _is_early_close_today(trading_client):
        print("Early-close day -- no macro carry.")
        common.log(None, "ALL", LEG, None, note="macro_skip_early_close")
        return

    session = _next_session(trading_client)
    events = economic_calendar.get_events_on(session) if session else []
    if not events:
        print(f"No macro release on the next session ({session}) -- nothing to do.")
        return

    quote = common.executor.get_latest_quote(data_client, orb.MACRO_UNDERLYING)
    qqq_now = (float(quote.bid_price) + float(quote.ask_price)) / 2
    direction = orb.macro_direction(_qqq_prior_closes(), qqq_now)
    if direction is None:
        common.log(None, orb.MACRO_UNDERLYING, LEG, None, note="macro_no_direction")
        common.notify(f"{', '.join(events)} on {session} but no QQQ trend direction -- no macro carry.")
        return
    symbol = orb.MACRO_PAIR[direction]

    positions = common.load_positions()
    held = common.broker_positions(trading_client)
    if symbol in positions or symbol in held:
        common.log(None, symbol, LEG, 1, note="macro_skip_same_symbol")
        common.notify(f"{', '.join(events)} on {session}: macro says {symbol}, already held -- skipped.")
        return

    equity = float(trading_client.get_account().equity)
    ask = float(common.executor.get_latest_quote(data_client, symbol).ask_price)
    existing = sum(abs(float(p.market_value)) for p in held.values())
    room = orb.MAX_TOTAL_EXPOSURE_PCT * equity - existing
    qty = int(min(equity * orb.TARGET_ALLOCATION_PCT, room) // ask)
    if qty < 1:
        common.log(None, symbol, LEG, 1, note="macro_skip_exposure_cap")
        common.notify(f"{', '.join(events)} on {session}: no room under the "
                      f"{orb.MAX_TOTAL_EXPOSURE_PCT:.0%} exposure cap -- skipped.")
        return

    order = common.buy(trading_client, data_client, symbol, qty, LEG)
    if order is None:
        common.notify(f"macro {symbol} buy didn't fill -- no carry tonight.")
        return
    filled_qty = int(float(order.filled_qty))
    price = float(order.filled_avg_price)
    stop_id = common.place_trailing_stop(trading_client, symbol, filled_qty, orb.OVERNIGHT_STOP_PCT, LEG)
    positions[symbol] = {
        "leg": LEG, "qty": filled_qty, "entry_price": price,
        "entry_time": dt.datetime.now(dt.timezone.utc).isoformat(),
        "stop_order_id": stop_id, "trail_pct": orb.OVERNIGHT_STOP_PCT, "hold_overnight": True,
    }
    common.save_positions(positions)
    common.log(order, symbol, LEG, 1)
    common.notify(f"MACRO BUY {filled_qty} {symbol} @ ${price:.2f} into {', '.join(events)} on {session} "
                  f"(QQQ {direction}: ${qqq_now:.2f} vs {orb.MACRO_TREND_WINDOW}-day SMA) | "
                  f"{orb.OVERNIGHT_STOP_PCT:.0%} trailing stop, sold 08:45 CT.")


if __name__ == "__main__":
    run()

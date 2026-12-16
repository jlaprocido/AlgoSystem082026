import datetime as dt
import json
import math
import time
from pathlib import Path

from alpaca.common.exceptions import APIError
from alpaca.trading.enums import OrderSide, TimeInForce
from alpaca.trading.requests import LimitOrderRequest, ReplaceOrderRequest, TrailingStopOrderRequest

from src import config
from src.data.market_data import get_bars
from src.notifications import notifier
from src.risk import risk_manager as rm
from src.strategy import orb
from src.trading import executor

# Shared plumbing for the ORB entrypoints in this package. Every job (signal_and_entry,
# force_flat, ...) is a short script built from these helpers, so the order/stop/log rules
# live in one place.
#
# Two facts about Alpaca shape most of this file:
#   1. The trailing stop is a NATIVE Alpaca order (type=trailing_stop), not something we poll.
#      Alpaca moves the stop up with the price and sells for us -- even between our runs. The
#      catch: a resting sell order "holds" the shares, so a second sell (force-flat, overnight
#      exit) is rejected for insufficient qty unless the stop is canceled first.
#   2. Because the stop can sell without us, every job starts with reconcile_positions(): if
#      positions.json says we hold something the broker no longer has, the stop fired, so we
#      log that fill and forget the position.

STATE_DIR = Path(__file__).resolve().parent.parent.parent.parent / "data" / "orb"
TRADE_LOG_PATH = STATE_DIR / "trade_log.csv"
POSITIONS_PATH = STATE_DIR / "positions.json"
HALT_PATH = STATE_DIR / "halt_state.json"
SCAN_METRICS_PATH = STATE_DIR / "scan_metrics.json"
EOD_STATE_PATH = STATE_DIR / "eod_summary_state.json"

SCAN_METRICS_KEEP = 60
# Statuses after which an order will never change again. "replaced" matters for stops: widening
# a trailing stop creates a NEW order and marks the old one replaced.
TERMINAL_STATUSES = {"filled", "canceled", "expired", "rejected", "done_for_day", "replaced"}


# --- notifications, logging, state files ---

def notify(message: str) -> None:
    # same rule as run_daily.notify(): a failed notification must never break trading. The ORB
    # bot has its own ntfy topic so its alerts can be shared without the SMA bot's.
    try:
        notifier.send_notification("ORB bot: " + message, topic=config.NTFY_TOPIC_ORB)
    except Exception as e:
        print(f"Notification failed (non-fatal): {e}")


def log(order, symbol: str, leg: str, signal, note: str = "") -> None:
    executor.log_trade(order, symbol, leg, signal, note=note, log_path=TRADE_LOG_PATH)


def load_positions() -> dict:
    if not POSITIONS_PATH.exists():
        return {}
    text = POSITIONS_PATH.read_text().strip()
    return json.loads(text) if text else {}


def save_positions(positions: dict) -> None:
    POSITIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    POSITIONS_PATH.write_text(json.dumps(positions, indent=2) + "\n")


def load_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def json_safe(x):
    # vwap can be NaN (no volume yet), which isn't valid JSON
    return None if isinstance(x, float) and math.isnan(x) else x


# --- clients and market clock ---

def clients():
    # orders go to the ORB account; market data uses the main keys (data isn't account-specific)
    return config.get_orb_trading_client(), config.get_alpaca_client()


def minutes_to_close(trading_client) -> float | None:
    """Minutes until today's close, or None if the market is closed right now."""
    clock = trading_client.get_clock()
    if not clock.is_open:
        return None
    return (clock.next_close - clock.timestamp).total_seconds() / 60


def broker_positions(trading_client) -> dict:
    """symbol -> Alpaca position, ORB ETFs only."""
    return {p.symbol: p for p in trading_client.get_all_positions() if p.symbol in orb.ALL_ETF_SYMBOLS}


def fetch_underlying_bars() -> dict:
    """1-minute regular-hours bars for the four sector underlyings, today plus ~20 sessions."""
    today = dt.date.today()
    start = today - dt.timedelta(days=orb.RVOL_LOOKBACK_DAYS + 10)
    end = today + dt.timedelta(days=1)
    # regular_hours() is not optional: Alpaca minute bars include pre-market, so without it the
    # "opening range" would be 4:00-4:30am ET
    return {u: orb.regular_hours(get_bars(u, start, end, interval="1m")) for u in orb.ETF_UNIVERSE}


# --- orders ---

def _now_hhmm() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%H%M")


def buy(trading_client, data_client, symbol: str, qty: int, leg: str):
    """Marketable-limit buy. Returns the final order (possibly partially filled), or None if
    nothing filled. Any unfilled remainder is canceled, so the order never fills later behind
    the bot's back."""
    quote = executor.get_latest_quote(data_client, symbol)
    limit_price = round(float(quote.ask_price) * 1.001, 2)
    # the time suffix makes the id unique per scan: a re-entry after a same-day stop-out would
    # otherwise reuse the morning's id and be rejected as a duplicate
    client_order_id = f"{symbol}-{leg}-{dt.date.today().isoformat()}-{_now_hhmm()}"
    order = trading_client.submit_order(LimitOrderRequest(
        symbol=symbol, qty=qty, side=OrderSide.BUY, time_in_force=TimeInForce.DAY,
        limit_price=limit_price, client_order_id=client_order_id,
    ))
    order = executor.reconcile_fill(trading_client, order.id)
    if order.status.value != "filled":
        try:
            trading_client.cancel_order_by_id(order.id)
        except APIError as e:
            print(f"Cancel of unfilled remainder failed (probably already done): {e}")
        order = wait_for_terminal(trading_client, order.id)

    filled = int(float(order.filled_qty or 0))
    if filled == 0:
        log(order, symbol, leg, 1)
        print(f"{symbol} buy did not fill (status={order.status.value}) -- giving up this scan.")
        return None
    return order


def wait_for_terminal(trading_client, order_id, timeout_s: int = 20):
    deadline = time.monotonic() + timeout_s
    order = trading_client.get_order_by_id(order_id)
    while order.status.value not in TERMINAL_STATUSES and time.monotonic() < deadline:
        time.sleep(1)
        order = trading_client.get_order_by_id(order_id)
    return order


def place_trailing_stop(trading_client, symbol: str, qty: int, trail_pct: float, leg: str) -> str | None:
    """Native Alpaca trailing stop. trail_pct is a fraction (0.02); Alpaca wants percent (2.0).
    GTC so it survives overnight -- note Alpaca only triggers it during regular hours."""
    try:
        order = trading_client.submit_order(TrailingStopOrderRequest(
            symbol=symbol, qty=qty, side=OrderSide.SELL, time_in_force=TimeInForce.GTC,
            trail_percent=round(trail_pct * 100, 4),
            client_order_id=f"{symbol}-{leg}-stop-{dt.date.today().isoformat()}-{_now_hhmm()}",
        ))
        return str(order.id)
    except APIError as e:
        # the position is open without protection -- say so loudly rather than crash
        notify(f"WARNING: could not place the trailing stop on {symbol} ({e}). Position is UNPROTECTED.")
        return None


def widen_trailing_stop(trading_client, symbol: str, stop_order_id: str | None, qty: int,
                        trail_pct: float, leg: str) -> str | None:
    """Change the trail. Replacing an order creates a NEW order id, which is what we return."""
    if stop_order_id:
        try:
            new = trading_client.replace_order_by_id(stop_order_id, ReplaceOrderRequest(trail=round(trail_pct * 100, 4)))
            return str(new.id)
        except APIError as e:
            print(f"Replace of {symbol} stop failed ({e}) -- placing a fresh stop instead.")
            cancel_stop(trading_client, stop_order_id)
    return place_trailing_stop(trading_client, symbol, qty, trail_pct, leg)


def cancel_stop(trading_client, stop_order_id: str | None):
    """Cancel a resting stop and wait until Alpaca confirms. Returns the final stop order (status
    'filled' means it fired before we got to it), or None if there was no stop."""
    if not stop_order_id:
        return None
    try:
        trading_client.cancel_order_by_id(stop_order_id)
    except APIError as e:
        # already filled / canceled / replaced -- the status check below tells us which
        print(f"Cancel of stop {stop_order_id} returned: {e}")
    # until the cancel is final the shares are still held for the stop, and a sell is rejected
    return wait_for_terminal(trading_client, stop_order_id)


def close_leg(trading_client, symbol: str, reason: str) -> None:
    """Exit one tracked position: cancel its stop FIRST, then close, then log the sell under the
    position's leg and remove it from positions.json."""
    positions = load_positions()
    pos = positions.get(symbol)
    if pos is None:
        return
    leg = pos["leg"]
    log(None, symbol, leg, 0, note=reason)

    stop = cancel_stop(trading_client, pos.get("stop_order_id"))
    if stop is not None and stop.status.value == "filled":
        # the stop beat us to it -- that IS the exit
        log(stop, symbol, leg, 0)
        print(f"{symbol}: trailing stop had already filled -- logged it as the exit.")
    else:
        try:
            order = trading_client.close_position(symbol)
            order = executor.reconcile_fill(trading_client, order.id)
            log(order, symbol, leg, 0)
            print(f"{symbol}: closed ({reason}), status={order.status.value}, avg={order.filled_avg_price}")
        except APIError as e:
            if e.code != rm.NO_POSITION_ERROR_CODE:
                raise
            print(f"{symbol}: no broker position to close.")
    positions.pop(symbol, None)
    save_positions(positions)


def reconcile_positions(trading_client) -> None:
    """Run first in every job: drop positions whose trailing stop fired since the last run."""
    positions = load_positions()
    if not positions:
        return
    held = broker_positions(trading_client)
    changed = False
    for symbol, pos in list(positions.items()):
        if symbol in held and int(float(held[symbol].qty)) > 0:
            continue
        leg = pos["leg"]
        stop = trading_client.get_order_by_id(pos["stop_order_id"]) if pos.get("stop_order_id") else None
        if stop is not None and stop.status.value == "filled":
            log(stop, symbol, leg, 0)
            pnl = (float(stop.filled_avg_price) / pos["entry_price"] - 1) if pos.get("entry_price") else 0.0
            notify(f"trailing stop filled: sold {stop.filled_qty} {symbol} @ ${float(stop.filled_avg_price):.2f} "
                   f"({pnl:+.2%} vs entry, leg {leg}).")
        else:
            log(None, symbol, leg, 0, note="position_closed_outside_bot")
            notify(f"{symbol} is no longer held but its stop didn't fill -- closed outside the bot? Dropped from state.")
        positions.pop(symbol)
        changed = True
    if changed:
        save_positions(positions)


# --- risk ---

def check_drawdown(trading_client) -> bool:
    """True if trading may proceed. On a breach: flatten everything, halt (ORB halt file only)."""
    breached, dd = rm.check_max_drawdown(trading_client, orb.MAX_DRAWDOWN_PCT)
    if not breached:
        return True
    for symbol in list(load_positions()):
        close_leg(trading_client, symbol, "max_drawdown_flatten")
    for symbol in broker_positions(trading_client):  # anything untracked, just in case
        rm.flatten_position(trading_client, symbol)
    rm.set_halted(f"Max drawdown {dd:.2%} breached limit {orb.MAX_DRAWDOWN_PCT:.2%}", path=HALT_PATH)
    log(None, "ALL", "orb", None, note=f"max_drawdown_breach_{dd:.2%}")
    notify(f"MAX DRAWDOWN BREACH ({dd:.2%}) -- all positions flattened, bot halted until manually cleared.")
    return False


def early_close_flatten(trading_client) -> bool:
    """On an early-close day (e.g. 12:00 CT) the 14:30 CT force-flat would run after the bell.
    Any job running within EARLY_CLOSE_GUARD_MIN of the close flattens everything instead of its
    normal work. Returns True if it flattened (the caller should stop)."""
    mins = minutes_to_close(trading_client)
    if mins is None or mins > orb.EARLY_CLOSE_GUARD_MIN:
        return False
    symbols = list(load_positions())
    for symbol in symbols:
        close_leg(trading_client, symbol, "early_close_flatten")
    print(f"{mins:.0f} min to the close -- early-close guard: flattened {symbols or 'nothing'}.")
    if symbols:
        notify(f"early close in {mins:.0f} min -- flattened {', '.join(symbols)}.")
    return True


def preflight(trading_client, job: str, notify_halt: bool = False) -> bool:
    """The common start of every job: reconcile, halt check, market-open check."""
    reconcile_positions(trading_client)
    if rm.is_halted(path=HALT_PATH):
        print("Halted (max drawdown previously breached) -- clear data/orb/halt_state.json after review.")
        if notify_halt:
            log(None, "ALL", "orb", None, note="halted")
            notify("still halted from a prior max-drawdown breach. Needs manual review/clear_halt().")
        return False
    if not trading_client.get_clock().is_open:
        print(f"Market is closed -- {job} has nothing to do.")
        log(None, "ALL", "orb", None, note="market_closed")
        return False
    return True

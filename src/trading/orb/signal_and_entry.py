import datetime as dt

from src.strategy import orb
from src.trading.orb import common

# Entry scan, 09:30 / 10:30 / 11:30 / 12:30 America/Chicago (cron-job.org -> workflow_dispatch).
# Scans the four sector underlyings and, if one broke out of its opening range on heavy volume,
# buys that sector's 3x bull or bear ETF with a native 2% trailing stop. One position at a time:
# a scan while anything is held does nothing (after a stop-out, a later scan can re-enter).

LEG = "orb"


def record_scan(result: dict) -> None:
    """Append this scan to scan_metrics.json (newest last, last 60 kept) for the dashboard."""
    sectors = {
        u: {k: common.json_safe(sig.get(k)) for k in ("rvol", "direction", "latest_price", "or_high", "or_low", "vwap")}
        for u, sig in result["all_sectors"].items()
    }
    entry = {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "chosen": result.get("underlying"),
        "symbol": result.get("symbol"),
        "direction": result.get("direction"),
        "sectors": sectors,
    }
    history = common.load_json(common.SCAN_METRICS_PATH, [])
    history.append(entry)
    common.save_json(common.SCAN_METRICS_PATH, history[-common.SCAN_METRICS_KEEP:])


def run() -> None:
    trading_client, data_client = common.clients()
    if not common.preflight(trading_client, "entry scan", notify_halt=True):
        return
    if not common.check_drawdown(trading_client):
        return
    if common.early_close_flatten(trading_client):
        return

    held = set(common.load_positions()) | set(common.broker_positions(trading_client))
    if held:
        print(f"Already holding {', '.join(sorted(held))} -- skipping entry scan.")
        return

    result = orb.scan_universe(common.fetch_underlying_bars())
    record_scan(result)

    rvols = {u: s["rvol"] for u, s in result["all_sectors"].items() if s.get("rvol") is not None}
    if result["direction"] is None:
        best = max(rvols.items(), key=lambda kv: kv[1]) if rvols else None
        best_str = f"{best[0]} {best[1]:.2f}x" if best else "n/a"
        common.log(None, "ALL", LEG, 0, note="no_signal")
        common.notify(f"no signal (best RVOL {best_str}, needs {orb.RVOL_THRESHOLD}x + breakout).")
        return

    symbol = result["symbol"]
    equity = float(trading_client.get_account().equity)
    ask = float(common.executor.get_latest_quote(data_client, symbol).ask_price)
    qty = int(equity * orb.TARGET_ALLOCATION_PCT // ask)
    if qty < 1:
        common.log(None, symbol, LEG, 1, note="size_below_one_share")
        print(f"Equity ${equity:,.2f} buys less than one {symbol} at ${ask:.2f} -- skipping.")
        return

    order = common.buy(trading_client, data_client, symbol, qty, LEG)
    if order is None:
        common.notify(f"{symbol} signal fired but the buy didn't fill -- no position.")
        return

    filled_qty = int(float(order.filled_qty))
    price = float(order.filled_avg_price)
    stop_id = common.place_trailing_stop(trading_client, symbol, filled_qty, orb.TRAILING_STOP_PCT, LEG)
    positions = common.load_positions()
    positions[symbol] = {
        "leg": LEG, "qty": filled_qty, "entry_price": price,
        "entry_time": dt.datetime.now(dt.timezone.utc).isoformat(),
        "stop_order_id": stop_id, "trail_pct": orb.TRAILING_STOP_PCT, "hold_overnight": False,
    }
    common.save_positions(positions)
    common.log(order, symbol, LEG, 1)

    common.notify(
        f"BUY {filled_qty} {symbol} @ ${price:.2f} | {result['direction']} breakout in {result['underlying']}, "
        f"RVOL {result['rvol']:.2f}x | {orb.TRAILING_STOP_PCT:.0%} trailing stop "
        f"(starts ~${price * (1 - orb.TRAILING_STOP_PCT):.2f})"
    )


if __name__ == "__main__":
    run()

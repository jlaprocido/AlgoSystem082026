from src.strategy import orb
from src.trading.orb import common

# Overnight extension, 13:45 America/Chicago (45 min before the 14:30 CT force-flat). An intraday
# "orb" position already up >= 1.5% is held overnight instead of force-flattened: its trailing
# stop is widened from 2% to 5% (overnight gaps would knock a 2% stop out on noise) and it's
# re-tagged "orb-ext". overnight_exit sells it at 08:45 CT next session.
#
# Trade-log pairing: the buy was logged under "orb" at entry. The extension is logged as a
# no-order row ("extended_overnight", strategy "orb-ext"), and the eventual sell is logged under
# "orb-ext" -- so a round trip whose sell is "orb-ext" belongs to the orb-ext leg.

NEW_LEG = "orb-ext"


def _unrealized_pct(broker_pos, pos: dict, data_client, symbol: str) -> float:
    # Alpaca's own number first (fraction since entry); fall back to the bid vs. our entry price
    if broker_pos is not None and getattr(broker_pos, "unrealized_plpc", None) not in (None, ""):
        return float(broker_pos.unrealized_plpc)
    bid = float(common.executor.get_latest_quote(data_client, symbol).bid_price)
    return bid / pos["entry_price"] - 1


def run() -> None:
    trading_client, data_client = common.clients()
    if not common.preflight(trading_client, "overnight extension"):
        return
    if common.early_close_flatten(trading_client):
        return

    positions = common.load_positions()
    held = common.broker_positions(trading_client)
    extended, skipped = [], []
    for symbol, pos in positions.items():
        if pos["leg"] != "orb":
            continue
        gain = _unrealized_pct(held.get(symbol), pos, data_client, symbol)
        if gain < orb.EXTEND_PROFIT_MIN:
            skipped.append(f"{symbol} {gain:+.2%}")
            continue
        pos["stop_order_id"] = common.widen_trailing_stop(
            trading_client, symbol, pos.get("stop_order_id"), pos["qty"], orb.OVERNIGHT_STOP_PCT, NEW_LEG)
        pos.update(leg=NEW_LEG, hold_overnight=True, trail_pct=orb.OVERNIGHT_STOP_PCT)
        common.log(None, symbol, NEW_LEG, 1, note="extended_overnight")
        extended.append(f"{symbol} ({gain:+.2%}, trail widened to {orb.OVERNIGHT_STOP_PCT:.0%})")
    common.save_positions(positions)

    if extended:
        common.notify(f"holding overnight: {', '.join(extended)}. Sold 08:45 CT next session.")
    elif skipped:
        print(f"Nothing up >= {orb.EXTEND_PROFIT_MIN:.1%}: {', '.join(skipped)} -- force-flat as usual.")
    else:
        print("No intraday position to evaluate.")


if __name__ == "__main__":
    run()

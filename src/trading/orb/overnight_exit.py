from src.trading.orb import common

# Overnight exit, 08:45 America/Chicago (15 min after the open). Sells everything held overnight:
# extended "orb-ext" trades and "orb-macro" carries. Waiting 15 minutes lets the opening auction
# settle so the sell doesn't fill at the widest spread of the day. Unlike Greg's original, the
# "held overnight" flag is cleared here (the position is removed from positions.json), so an
# extended position can't sit forever and block every future entry.


def run() -> None:
    trading_client, _ = common.clients()
    if not common.preflight(trading_client, "overnight exit"):
        return

    to_close = [s for s, p in common.load_positions().items() if p.get("hold_overnight")]
    for symbol in to_close:
        common.close_leg(trading_client, symbol, "overnight_exit")

    if to_close:
        common.notify(f"overnight exit: sold {', '.join(to_close)}.")
    else:
        print("Overnight exit: nothing held overnight.")


if __name__ == "__main__":
    run()

from src.trading.orb import common

# Force-flat, 14:30 America/Chicago (30 min before the 15:00 CT close). Sells every position not
# marked hold_overnight -- i.e. every intraday "orb" trade that overnight_extend didn't promote.
# Extended ("orb-ext") and macro ("orb-macro") positions are left alone; overnight_exit sells
# them next morning.


def run() -> None:
    trading_client, _ = common.clients()
    if not common.preflight(trading_client, "force-flat"):
        return

    to_close = [s for s, p in common.load_positions().items() if not p.get("hold_overnight")]
    for symbol in to_close:
        common.close_leg(trading_client, symbol, "force_flat")

    kept = [f"{s} ({p['leg']})" for s, p in common.load_positions().items()]
    if to_close:
        common.notify(f"force-flat: sold {', '.join(to_close)}."
                      + (f" Holding overnight: {', '.join(kept)}." if kept else ""))
    else:
        print("Force-flat: nothing intraday to close.")


if __name__ == "__main__":
    run()

import datetime as dt

from src.risk import risk_manager as rm
from src.trading import executor
from src.trading.orb import common

# End-of-day summary, 15:15 America/Chicago (after the 15:00 CT close). Read-only: equity, day
# and total P&L, drawdown, and what's being held overnight. Runs even when the market is closed
# (it's after the bell by design), so it skips the market-open check the trading jobs do.


def _already_sent_today(state: dict) -> bool:
    return state.get("last_sent_date") == dt.date.today().isoformat()


def run() -> None:
    # a manual workflow_dispatch on top of the scheduled run is possible, so dedup per day
    state = common.load_json(common.EOD_STATE_PATH, {})
    if _already_sent_today(state):
        print("ORB EOD summary already sent today -- skipping.")
        return

    trading_client, _ = common.clients()
    common.reconcile_positions(trading_client)

    account = trading_client.get_account()
    equity = float(account.equity)
    last_equity = float(account.last_equity)
    day_pnl = equity - last_equity
    day_pct = day_pnl / last_equity if last_equity > 0 else 0.0
    # max_drawdown_pct=1.0 can never "breach" -- read-only reuse for the drawdown number
    _, drawdown = rm.check_max_drawdown(trading_client, max_drawdown_pct=1.0)

    message = (f"EOD: equity ${equity:,.2f} ({day_pct:+.2%}, ${day_pnl:+,.2f} today), "
               f"drawdown {drawdown:.2%} from peak")

    # total P&L since the strategy's first fill, not since the account was funded
    start = executor.find_strategy_start_date(log_path=common.TRADE_LOG_PATH)
    if start:
        dates, history = rm.get_real_equity_history(trading_client)
        start_equity = next((e for d, e in zip(dates, history) if d >= start), None)
        if start_equity:
            message += f", total PnL since {start} {equity / start_equity - 1:+.2%} (${equity - start_equity:+,.2f})"

    held = common.load_positions()
    if held:
        message += ". Overnight: " + ", ".join(f"{p['qty']} {s} ({p['leg']}, {p['trail_pct']:.0%} trail)"
                                               for s, p in held.items())
    else:
        message += ". Flat overnight."
    if rm.is_halted(path=common.HALT_PATH):
        message += " HALTED (max drawdown) -- needs manual clear."

    print(message)
    common.notify(message)
    state["last_sent_date"] = dt.date.today().isoformat()
    common.save_json(common.EOD_STATE_PATH, state)


if __name__ == "__main__":
    run()

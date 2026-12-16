import os

from dotenv import load_dotenv
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.trading.client import TradingClient

load_dotenv()  # reads the .env file into environment variables

STOCK_UNIVERSE = ["SPY", "AAPL", "GOOG"]

ALPACA_API_KEY = os.environ["ALPACA_API_KEY"]
ALPACA_SECRET_KEY = os.environ["ALPACA_API_SECRET"]

# push notifications via ntfy.sh (free, no account) -- see src/notifications/notifier.py.
# Replaced email-to-SMS after two different carrier/gateway domains both silently failed to
# deliver -- email relay failures happen asynchronously (a bounce email arrives later), so a
# script can't detect them at send time at all. ntfy is a plain synchronous HTTPS POST instead.
#
# optional (unlike the Alpaca keys above): this file is imported by every research/backtest
# script via market_data.py, and none of those need notifications configured to run, so a
# missing value here is checked lazily inside send_notification() rather than crashing every import
NTFY_TOPIC = os.environ.get("NTFY_TOPIC")
# the ORB strategy's alerts go to their own topic, so they can be shared without the SMA ones
NTFY_TOPIC_ORB = os.environ.get("NTFY_TOPIC_ORB")

# explicit and visible on purpose -- flipping this to False is the one line that turns on
# real order placement against real money, so it should never be buried in a default argument
ALPACA_PAPER = True


def get_alpaca_client() -> StockHistoricalDataClient:
    return StockHistoricalDataClient(ALPACA_API_KEY, ALPACA_SECRET_KEY)


def get_alpaca_trading_client() -> TradingClient:
    return TradingClient(ALPACA_API_KEY, ALPACA_SECRET_KEY, paper=ALPACA_PAPER)


def get_orb_trading_client() -> TradingClient:
    # The ORB strategy trades its own Alpaca paper account: sharing one with the AAPL SMA bot
    # would mix buying power (SMA already uses all of it at 2x), trip one account-wide drawdown
    # kill switch for both, and blend both strategies into one Sharpe ratio. Market data still
    # comes from get_alpaca_client() -- data isn't account-specific. Read lazily (not at import)
    # so nothing else breaks before the ORB keys are added.
    key, secret = os.environ.get("ORB_ALPACA_API_KEY"), os.environ.get("ORB_ALPACA_API_SECRET")
    if not key or not secret:
        raise ValueError("ORB_ALPACA_API_KEY / ORB_ALPACA_API_SECRET aren't set -- see .env.example.")
    return TradingClient(key, secret, paper=ALPACA_PAPER)

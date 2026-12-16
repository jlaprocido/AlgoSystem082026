import csv
import datetime as dt
import html
import json
import re
import shutil
import sys
import traceback
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config import get_orb_trading_client
from src.dashboard import build_dashboard as sma
from src.data import economic_calendar
from src.risk import risk_manager as rm
from src.strategy import orb
from src.trading import executor

# The ORB strategy's page, published next to the SMA page by the same Pages build
# (publish_dashboard.yml runs this right after build_dashboard). Output: public/orb/index.html,
# plus public/orb/backtest.json (a copy of data/orb/backtest_results.json) so jameslaprocido.com
# can read the statistical-test result without scraping HTML.
#
# Same rule as the SMA page: a static page, no JavaScript, inline SVG. Unlike the SMA page this
# one must NEVER fail the build -- the ORB account may not be connected yet (no keys), and a
# crash here would also stop the SMA page from deploying. So: no keys -> a "Not live yet" page;
# any other error -> print it, write a fallback page, exit 0.

ROOT = Path(__file__).resolve().parent.parent.parent
ORB_DIR = ROOT / "data" / "orb"
TRADE_LOG_PATH = ORB_DIR / "trade_log.csv"
POSITIONS_PATH = ORB_DIR / "positions.json"
HALT_STATE_PATH = ORB_DIR / "halt_state.json"
SCAN_METRICS_PATH = ORB_DIR / "scan_metrics.json"
BACKTEST_PATH = ORB_DIR / "backtest_results.json"
OUTPUT_DIR = sma.OUTPUT_DIR / "orb"

BENCHMARK_SYMBOL = orb.MACRO_UNDERLYING  # QQQ: the strategy's home index, unlevered
LEGS = ["orb", "orb-ext", "orb-macro"]
LEG_NAMES = {"orb": "Intraday breakout", "orb-ext": "Overnight extension", "orb-macro": "Macro carry"}
SECTOR_NAMES = {"QQQ": "Nasdaq-100", "XLK": "Technology", "XLF": "Financials", "SOXX": "Semiconductors"}
P_VALUE_PASS = 0.05          # same convention as tests/README: p < 0.05 = passed
MACRO_CALENDAR_WARN_DAYS = 30
RECENT_SCANS = 10
CT = ZoneInfo("America/Chicago")

BACKTEST_MISSING_MSG = (
    "Backtest not run yet -- run tests/orb/orb.py and the two MCPT scripts "
    "(VS Code: Run and Debug -&gt; ORB: ...) and commit data/orb/backtest_results.json"
)

# Reuse the SMA page's stylesheet verbatim (one palette, one place to change it), un-doubling the
# braces its .format() template needs, then add the few rules only this page uses.
_SMA_STYLE = re.search(r"<style>.*?</style>", sma.PAGE_TEMPLATE, re.S).group(0)  # type: ignore[union-attr]
STYLE = _SMA_STYLE.replace("{{", "{").replace("}}", "}").replace("</style>", """
  .notice { background: var(--soft); border: 1px solid var(--rule); padding: 12px 16px; border-radius: 4px; margin-bottom: 24px; }
  .warn { background: #fff4e0; border: 1px solid #b26a00; color: #7a4800; padding: 12px 16px; border-radius: 4px; margin-bottom: 24px; }
  .card h3 { font: 600 .8rem var(--sans); letter-spacing: 0.1em; text-transform: uppercase; color: var(--muted); margin: 20px 0 8px; }
  .pill { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: .8rem; font-weight: 600; }
  .pill-pass { background: #e0f1ea; color: var(--accent); }
  .pill-fail { background: #fde8e6; color: var(--neg); }
  .chosen td { background: #eef7f2; }
</style>""")

PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="1800">
<title>Leveraged ETF ORB Bot | James Laprocido</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=Newsreader:opsz,wght@6..72,400;6..72,500;6..72,600;6..72,700&display=swap" rel="stylesheet">
{style}
</head>
<body>
  <header class="site-header">
    <div class="wrap">
      <a class="brand" href="{portfolio_url}">James Laprocido</a>
      <nav><a href="{portfolio_url}">Portfolio</a><a href="{repo_url}">GitHub</a></nav>
    </div>
  </header>
  <section class="hero">
    <div class="wrap">
      <p class="eyebrow">{eyebrow}</p>
      <h1>Leveraged ETF ORB Bot</h1>
      <div class="actions">
        <a class="btn" href="{portfolio_url}">&larr; Portfolio</a>
        <a class="btn btn--line" href="{repo_url}">View code</a>
      </div>
      <p class="strategies">Strategies: <a href="../">SMA</a> &middot; <a href="./" aria-current="page">ORB</a></p>
      <p class="updated">Last updated: {updated_at} UTC</p>
    </div>
  </section>
  <main>
    <div class="wrap">
      {banners}
      <div class="stats">
        <div class="stat"><div class="label">Equity</div><div class="value">{equity}</div></div>
        <div class="stat"><div class="label">Today's PnL</div><div class="value {pnl_class}">{daily_pnl}</div></div>
        <div class="stat"><div class="label">Total PnL</div><div class="value {total_pnl_class}">{total_pnl}</div></div>
        <div class="stat"><div class="label">Drawdown from Peak</div><div class="value">{drawdown}</div></div>
        <div class="stat"><div class="label">Sharpe Ratio</div><div class="value">{sharpe}</div></div>
        <div class="stat"><div class="label">Position</div><div class="value">{position}</div></div>
      </div>
      <div class="card">
        <h2>Equity vs. {benchmark} Buy &amp; Hold</h2>
        <div class="subhead">{chart_subhead}</div>
        {equity_svg}
      </div>
      {leg_card}
      {scan_card}
      {backtest_card}
      {positions_card}
      <div class="card">
        <h2>Recent Activity</h2>
        <div class="subhead">{trade_count} entries, newest first. Scroll for the full log.</div>
        <div class="table-wrap">
        <table>
          <thead><tr><th>Date &amp; Time (UTC)</th><th>Leg</th><th>Symbol</th><th>Side</th><th class="num">Qty</th><th class="num">Price</th><th>Status</th></tr></thead>
          <tbody>
            {trade_rows}
          </tbody>
        </table>
        </div>
      </div>
    </div>
  </main>
  <footer>
    <div class="wrap">
      Paper trading via Alpaca, on its own account (separate from the SMA bot). Not investment advice.<br>
      {macro_note}<br>
      This page reloads in your browser every 30 minutes; the numbers change only when the bot runs.
    </div>
  </footer>
</body>
</html>
"""


# --- state files (each one optional: a missing or broken file renders as "nothing yet") ---

def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def read_trade_log(path: Path | None = None) -> list[dict]:
    path = path or TRADE_LOG_PATH
    if not path.exists():
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


# --- realized P&L per leg ---

def _fill_time(row: dict) -> str:
    return row.get("filled_at") or row.get("timestamp") or ""


def compute_leg_pnl(rows: list[dict]) -> dict:
    """Realized P&L per leg from the trade log, by pairing buy and sell FILLS per symbol.

    A round trip is a buy fill (plus any further buys while it's open) followed by the sell
    fill(s) that bring that symbol back to zero. It's credited to the leg of its buy -- except
    that a round trip closed by an 'orb-ext' sell goes entirely to 'orb-ext': the live code buys
    under 'orb', logs a non-order 'extended_overnight' row at 13:45 CT, and sells next morning
    under 'orb-ext', so the extension leg owns the whole trade. Still-open positions are not
    counted (nothing is realized yet).

    Returns {leg: {"trades": int, "wins": int, "win_rate": float | None, "realized": float}}.
    """
    fills = [r for r in rows if r.get("status") == "filled" and r.get("side") in ("buy", "sell")]
    fills.sort(key=_fill_time)

    out = {leg: {"trades": 0, "wins": 0, "win_rate": None, "realized": 0.0} for leg in LEGS}
    open_trips: dict[str, dict] = {}   # symbol -> {"leg", "qty", "cost", "pnl"}

    for r in fills:
        try:
            qty = float(r.get("filled_qty") or r.get("qty") or 0)
            price = float(r.get("filled_avg_price") or 0)
        except ValueError:
            continue
        if qty <= 0 or price <= 0:
            continue
        sym, leg = r.get("symbol", ""), r.get("strategy", "")

        if r["side"] == "buy":
            trip = open_trips.setdefault(sym, {"leg": leg, "qty": 0.0, "cost": 0.0, "pnl": 0.0})
            trip["qty"] += qty
            trip["cost"] += qty * price
            continue

        trip = open_trips.get(sym)
        if trip is None or trip["qty"] <= 0:
            continue  # a sell with no logged buy (e.g. log started mid-trade): can't price it
        sold = min(qty, trip["qty"])
        avg_cost = trip["cost"] / trip["qty"]
        trip["pnl"] += (price - avg_cost) * sold
        trip["cost"] -= avg_cost * sold
        trip["qty"] -= sold
        if leg == "orb-ext":
            trip["leg"] = "orb-ext"

        if trip["qty"] <= 1e-9:
            bucket = out.setdefault(trip["leg"], {"trades": 0, "wins": 0, "win_rate": None, "realized": 0.0})
            bucket["trades"] += 1
            bucket["wins"] += 1 if trip["pnl"] > 0 else 0
            bucket["realized"] += trip["pnl"]
            del open_trips[sym]

    for bucket in out.values():
        bucket["win_rate"] = bucket["wins"] / bucket["trades"] if bucket["trades"] else None
    return out


def _money(v: float) -> str:
    sign = "-" if v < 0 else "+"
    return f"{sign}${abs(v):,.2f}"


def build_leg_card(leg_pnl: dict) -> str:
    rows = []
    total = {"trades": 0, "wins": 0, "realized": 0.0}
    for leg in LEGS:
        b = leg_pnl.get(leg, {"trades": 0, "wins": 0, "win_rate": None, "realized": 0.0})
        total["trades"] += b["trades"]
        total["wins"] += b["wins"]
        total["realized"] += b["realized"]
        rows.append(_leg_row(f"{LEG_NAMES[leg]} <span class='muted'>({leg})</span>", b))
    total["win_rate"] = total["wins"] / total["trades"] if total["trades"] else None
    rows.append(_leg_row("<strong>All legs</strong>", total))
    return (
        '<div class="card"><h2>P&amp;L by Leg</h2>'
        '<div class="subhead">Realized from closed round trips in the trade log. Open positions are not counted.</div>'
        '<div class="table-wrap"><table>'
        '<thead><tr><th>Leg</th><th class="num">Trades</th><th class="num">Win rate</th><th class="num">Realized</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div></div>'
    )


def _leg_row(name: str, b: dict) -> str:
    win = f"{b['win_rate']:.0%}" if b.get("win_rate") is not None else "&mdash;"
    cls = "positive" if b["realized"] > 0 else ("negative" if b["realized"] < 0 else "")
    realized = _money(b["realized"]) if b["trades"] else "&mdash;"
    return (f"<tr><td>{name}</td><td class='num'>{b['trades']}</td><td class='num'>{win}</td>"
            f"<td class='num {cls}'>{realized}</td></tr>")


# --- sector scan ---

def _ct_time(raw: str, fmt: str = "%m-%d %H:%M CT") -> str:
    try:
        return dt.datetime.fromisoformat(raw).astimezone(CT).strftime(fmt)
    except (TypeError, ValueError):
        return raw or "&mdash;"


def _rvol_cell(rvol) -> str:
    if rvol is None:
        return '<td class="num muted">&mdash;</td>'
    cls = "positive" if rvol >= orb.RVOL_THRESHOLD else "muted"
    return f'<td class="num {cls}">{rvol:.2f}x</td>'


def _direction_cell(direction) -> str:
    if direction == "bull":
        return '<td class="side-buy">Bull &#9650;</td>'
    if direction == "bear":
        return '<td class="side-sell">Bear &#9660;</td>'
    return '<td class="muted">&mdash;</td>'


def build_scan_card(scans: list) -> str:
    head = (f'<div class="card"><h2>Sector Scan</h2><div class="subhead">Opening-range volume vs. its '
            f'{orb.RVOL_LOOKBACK_DAYS}-day average (RVOL). A sector qualifies at {orb.RVOL_THRESHOLD:.1f}x or more '
            'with a breakout confirmed by VWAP; the highest qualifying RVOL is traded.</div>')
    if not isinstance(scans, list) or not scans:
        return head + '<p class="muted">No scans logged yet.</p></div>'

    latest = scans[-1]
    sectors = latest.get("sectors") or {}
    chosen = latest.get("chosen")
    rows = []
    for u, pair in orb.ETF_UNIVERSE.items():
        s = sectors.get(u) or {}
        price = s.get("latest_price")
        or_high, or_low = s.get("or_high"), s.get("or_low")
        rng = (f"${or_low:,.2f} &ndash; ${or_high:,.2f}" if or_low is not None and or_high is not None else "&mdash;")
        is_chosen = u == chosen
        tr = '<tr class="chosen">' if is_chosen else "<tr>"
        rows.append(
            f"{tr}"
            f"<td>{html.escape(SECTOR_NAMES.get(u, u))} <span class='muted'>({u}: {pair['bull']}/{pair['bear']})</span></td>"
            f"{_rvol_cell(s.get('rvol'))}{_direction_cell(s.get('direction'))}"
            f"<td class='num'>{f'${price:,.2f}' if price is not None else '&mdash;'}</td>"
            f"<td class='num'>{rng}</td>"
            f"<td>{'<strong>Traded ' + html.escape(latest.get('symbol') or '') + '</strong>' if is_chosen else ''}</td></tr>"
        )
    outcome = (f"Chose {html.escape(SECTOR_NAMES.get(chosen, chosen))} -&gt; {html.escape(latest.get('symbol') or '')}"
               if chosen else "No sector qualified")
    latest_html = (
        f"<h3>Latest scan &middot; {_ct_time(latest.get('timestamp', ''))} &middot; {outcome}</h3>"
        '<div class="table-wrap"><table><thead><tr><th>Sector</th><th class="num">RVOL</th><th>Breakout</th>'
        '<th class="num">Price</th><th class="num">Opening range</th><th>Chosen</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )

    recent_rows = []
    for scan in reversed(scans[-RECENT_SCANS:]):
        secs = scan.get("sectors") or {}
        cells = "".join(_rvol_cell((secs.get(u) or {}).get("rvol")) for u in orb.ETF_UNIVERSE)
        sym = scan.get("symbol")
        if sym:
            arrow = "&#9650;" if scan.get("direction") == "bull" else "&#9660;"
            cls = "side-buy" if scan.get("direction") == "bull" else "side-sell"
            signal = f'<td class="{cls}">{arrow} {html.escape(sym)}</td>'
        else:
            signal = '<td class="muted">No signal</td>'

        recent_rows.append(f"<tr><td>{_ct_time(scan.get('timestamp', ''))}</td>{cells}{signal}</tr>")
    header_cells = "".join(f'<th class="num">{u}</th>' for u in orb.ETF_UNIVERSE)
    recent_html = (
        f"<h3>Recent scans (last {min(len(scans), RECENT_SCANS)})</h3>"
        f'<div class="table-wrap"><table><thead><tr><th>Time</th>{header_cells}<th>Signal</th></tr></thead>'
        f'<tbody>{"".join(recent_rows)}</tbody></table></div>'
    )
    return head + latest_html + recent_html + "</div>"


# --- backtest & statistical test ---

def _fmt(v, kind: str) -> str:
    if not isinstance(v, (int, float)):
        return "&mdash;"
    if kind == "pct":
        return f"{v:+.1%}"
    if kind == "dd":  # backtests may store drawdown as -0.12 or 0.12; show it like the stat tile
        return f"{abs(v):.1%}"
    if kind == "pct0":
        return f"{v:.0%}"
    if kind == "int":
        return f"{int(v):,}"
    return f"{v:.2f}"


def _metrics_row(name: str, m: dict) -> str:
    m = m or {}
    return (f"<tr><td>{name}</td><td class='num'>{_fmt(m.get('sharpe'), 'num')}</td>"
            f"<td class='num'>{_fmt(m.get('profit_factor'), 'num')}</td>"
            f"<td class='num'>{_fmt(m.get('total_return'), 'pct')}</td>"
            f"<td class='num'>{_fmt(m.get('max_drawdown'), 'dd')}</td>"
            f"<td class='num'>{_fmt(m.get('n_trades'), 'int')}</td>"
            f"<td class='num'>{_fmt(m.get('win_rate'), 'pct0')}</td></tr>")


def mcpt_verdict(p) -> str:
    if not isinstance(p, (int, float)):
        return '<span class="muted">not run yet</span>'
    if p < P_VALUE_PASS:
        return f'<span class="pill pill-pass">passed</span> p = {p:.3f}'
    return f'<span class="pill pill-fail">not passed</span> p = {p:.3f}'


def _date(raw) -> str:
    return html.escape(str(raw)[:10]) if raw else "&mdash;"


def build_backtest_card(results: dict | None) -> str:
    head = '<div class="card"><h2>Backtest &amp; Statistical Test</h2>'
    if not isinstance(results, dict) or not results:
        return head + f'<p class="muted">{BACKTEST_MISSING_MSG}</p></div>'

    bt = results.get("backtest") or {}
    parts = []
    if bt:
        legs = bt.get("legs") or {}
        thr = bt.get("rvol_threshold")
        parts.append(
            f'<div class="subhead">Generated {_date(bt.get("generated_at"))} &middot; data '
            f'{_date(bt.get("data_start"))} to {_date(bt.get("data_end"))} &middot; '
            f'{html.escape(str(bt.get("interval", "")))} bars'
            + (f" &middot; RVOL threshold {thr:.1f}x" if isinstance(thr, (int, float)) else "") + "</div>"
        )
        rows = [_metrics_row(f"{LEG_NAMES.get(leg, leg)} <span class='muted'>({leg})</span>", legs.get(leg))
                for leg in LEGS if leg in legs]
        if "combined" in legs:
            rows.append(_metrics_row("<strong>Combined</strong>", legs["combined"]))
        if bt.get("walkforward"):
            rows.append(_metrics_row("Walk-forward <span class='muted'>(out-of-sample)</span>", bt["walkforward"]))
        parts.append(
            '<div class="table-wrap"><table><thead><tr><th>Leg</th><th class="num">Sharpe</th>'
            '<th class="num">Profit factor</th><th class="num">Total return</th><th class="num">Max drawdown</th>'
            '<th class="num">Trades</th><th class="num">Win rate</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
        )
    else:
        parts.append('<p class="muted">Backtest metrics not generated yet (run tests/orb/orb.py).</p>')

    test_rows = []
    for key, name in (("insample_mcpt", "In-sample permutation test"),
                      ("walkforward_mcpt", "Walk-forward permutation test")):
        t = results.get(key) or {}
        bits = []
        if isinstance(t.get("n_permutations"), (int, float)):
            bits.append(f"{int(t['n_permutations']):,} permutations")
        if t.get("metric"):
            bits.append(html.escape(str(t["metric"])))
        if t.get("generated_at"):
            bits.append(f"run {_date(t['generated_at'])}")
        detail = ", ".join(bits) or "&mdash;"
        test_rows.append(f"<tr><td>{name}</td><td>{mcpt_verdict(t.get('p_value'))}</td><td class='muted'>{detail}</td></tr>")
    stats = bt.get("stats") or {}
    if isinstance(stats.get("t_test_p"), (int, float)):
        test_rows.append(f"<tr><td>t-test on trade returns</td><td>p = {stats['t_test_p']:.3f}</td><td></td></tr>")
    ci = stats.get("bootstrap_sharpe_ci95")
    if isinstance(ci, list) and len(ci) == 2 and all(isinstance(x, (int, float)) for x in ci):
        test_rows.append(f"<tr><td>Bootstrap Sharpe, 95% CI</td><td>{ci[0]:.2f} to {ci[1]:.2f}</td><td></td></tr>")
    parts.append(
        f"<h3>Statistical tests (passed = p &lt; {P_VALUE_PASS})</h3>"
        '<div class="table-wrap"><table><thead><tr><th>Test</th><th>Result</th><th>Detail</th></tr></thead>'
        f'<tbody>{"".join(test_rows)}</tbody></table></div>'
    )
    return head + "".join(parts) + "</div>"


# --- open positions and activity ---

def build_positions_card(positions: dict) -> str:
    if not isinstance(positions, dict) or not positions:
        body = '<tr><td colspan="6" class="muted">Flat -- no open positions.</td></tr>'
    else:
        rows = []
        for sym, p in positions.items():
            price = p.get("entry_price")
            trail = p.get("trail_pct")
            rows.append(
                f"<tr><td>{html.escape(sym)}</td><td>{html.escape(str(p.get('leg', '')))}</td>"
                f"<td class='num'>{html.escape(str(p.get('qty', '')))}</td>"
                f"<td class='num'>{f'${price:,.2f}' if isinstance(price, (int, float)) else '&mdash;'}</td>"
                f"<td>{_ct_time(p.get('entry_time', ''))}</td>"
                f"<td class='num'>{f'{trail:.1%}' if isinstance(trail, (int, float)) else '&mdash;'}"
                f"{' &middot; overnight' if p.get('hold_overnight') else ''}</td></tr>"
            )
        body = "".join(rows)
    return (
        '<div class="card"><h2>Open Positions</h2><div class="table-wrap"><table>'
        '<thead><tr><th>Symbol</th><th>Leg</th><th class="num">Qty</th><th class="num">Entry</th>'
        '<th>Entered</th><th class="num">Trailing stop</th></tr></thead>'
        f'<tbody>{body}</tbody></table></div></div>'
    )


def position_display(positions: dict) -> str:
    if not isinstance(positions, dict) or not positions:
        return "Flat"
    return ", ".join(f"{html.escape(str(p.get('qty', '')))} {html.escape(sym)}" for sym, p in positions.items())


def build_trade_rows_html(trades: list[dict]) -> str:
    if not trades:
        return '<tr><td colspan="7" class="muted">No activity logged yet.</td></tr>'
    rows = []
    for t in trades:
        side = (t.get("side") or "").lower()
        side_class = "side-buy" if side == "buy" else ("side-sell" if side == "sell" else "muted")
        raw_price = t.get("filled_avg_price") or t.get("limit_price") or ""
        try:
            price = f"${float(raw_price):,.2f}" if raw_price else "&mdash;"
        except ValueError:
            price = "&mdash;"
        qty = t.get("qty") or ""
        status = t.get("status", "")
        status_class = "status-ok" if status == "filled" else ("status-bad" if "breach" in status or status == "halted" else "")
        rows.append(
            "<tr>"
            f"<td>{html.escape(sma.format_timestamp(t.get('timestamp', '')))}</td>"
            f"<td>{html.escape(t.get('strategy', '')) or '&mdash;'}</td>"
            f"<td>{html.escape(t.get('symbol', '')) or '&mdash;'}</td>"
            f"<td class='{side_class}'>{html.escape(side.capitalize()) if side else '&mdash;'}</td>"
            f"<td class='num'>{html.escape(qty) if qty and qty != '0' else '&mdash;'}</td>"
            f"<td class='num'>{price}</td>"
            f"<td class='{status_class}'>{html.escape(sma.format_status(status))}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def macro_calendar_note(today: dt.date | None = None) -> tuple[str, str]:
    """(footer note, warning banner or ''). The macro leg needs the hardcoded release calendar
    extended every year -- warn a month ahead so it never silently stops trading."""
    today = today or dt.date.today()
    ends = economic_calendar.macro_calendar_ends()
    days = (ends - today).days
    note = f"Macro-event calendar (NFP/FOMC/CPI) covers dates through {ends.isoformat()}."
    if days < MACRO_CALENDAR_WARN_DAYS:
        when = f"ends in {days} days" if days >= 0 else f"ended {-days} days ago"
        warn = (f'<div class="warn">Macro calendar {when} ({ends.isoformat()}) -- extend '
                "src/data/economic_calendar.py or the macro-carry leg stops trading.</div>")
        return note, warn
    return note, ""


# --- live account numbers ---

def live_account_section(client) -> dict:
    """Everything that needs the ORB Alpaca account. Raises if the account can't be read."""
    account = client.get_account()
    equity = float(account.equity)
    last_equity = float(account.last_equity)
    daily = (equity - last_equity) / last_equity if last_equity > 0 else 0.0
    _, drawdown = rm.check_max_drawdown(client, max_drawdown_pct=1.0)

    # same windowing as the SMA page: history + today's live point, trimmed to the first ORB fill
    all_dates, all_equity = rm.get_real_equity_history(client)
    today = dt.datetime.now(ZoneInfo("America/New_York")).date()
    if today.weekday() < 5 and (not all_dates or all_dates[-1] < today):
        all_dates, all_equity = all_dates + [today], all_equity + [equity]
    start = executor.find_strategy_start_date(log_path=TRADE_LOG_PATH)
    pts = [(d, e) for d, e in zip(all_dates, all_equity) if not start or d >= start]
    dates, series = [d for d, _ in pts], [e for _, e in pts]

    total = equity / series[0] - 1 if series else None
    if len(dates) >= 2:
        ratios = sma.build_benchmark_series(BENCHMARK_SYMBOL, dates)
        bench = [series[0] * r for r in ratios] if ratios else None
        subhead = f"Since {dates[0].strftime('%b %d, %Y')} ({'first ORB fill' if start else 'account funded, no trades yet'})"
        if ratios and total is not None:
            subhead += f" -- Strategy {total:+.2%} vs. {BENCHMARK_SYMBOL} Buy & Hold {ratios[-1] - 1:+.2%}"
        chart = sma.build_chart_svg(dates, series, bench)
    else:
        subhead = "Not enough history yet -- no trades placed"
        chart = sma.build_chart_svg([], [], None)
    sharpe = sma.compute_sharpe_ratio(series)

    return {
        "equity": f"${equity:,.2f}",
        "daily_pnl": f"{daily:+.2%}", "pnl_class": "positive" if daily >= 0 else "negative",
        "total_pnl": f"{total:+.2%}" if total is not None else "N/A",
        "total_pnl_class": ("positive" if total >= 0 else "negative") if total is not None else "",
        "drawdown": f"{drawdown:.2%}",
        "sharpe": f"{sharpe:.2f}" if sharpe is not None else "N/A",
        "chart_subhead": html.escape(subhead),
        "equity_svg": chart,
    }


NOT_LIVE = {
    "equity": "N/A", "daily_pnl": "N/A", "pnl_class": "", "total_pnl": "N/A", "total_pnl_class": "",
    "drawdown": "N/A", "sharpe": "N/A",
    "chart_subhead": "Not live yet -- ORB account not connected",
    "equity_svg": "<p class='muted'>The equity chart appears once the ORB paper account is connected and trading.</p>",
}


def render_page(live: dict | None, notice: str = "") -> str:
    """The whole page. live=None renders the 'Not live yet' version: same .stat blocks, values N/A."""
    positions = read_json(POSITIONS_PATH, {})
    halt = read_json(HALT_STATE_PATH, {})
    trades = read_trade_log()
    note, warn = macro_calendar_note()

    banners = []
    if isinstance(halt, dict) and halt.get("halted"):
        reason = html.escape(str(halt.get("reason", "max drawdown breached")))
        banners.append(f'<div class="halted-banner">HALTED -- {reason}. Awaiting manual review.</div>')
    if notice:
        banners.append(f'<div class="notice">{notice}</div>')
    if warn:
        banners.append(warn)

    values = dict(NOT_LIVE if live is None else live)
    values["position"] = position_display(positions) if live is not None else "N/A"
    return PAGE_TEMPLATE.format(
        style=STYLE,
        portfolio_url=sma.PORTFOLIO_URL, repo_url=sma.REPO_URL,
        eyebrow="Live paper trading" if live is not None else "Not live yet",
        updated_at=dt.datetime.now(dt.timezone.utc).strftime("%m-%d-%Y %H:%M:%S"),
        banners="\n      ".join(banners),
        benchmark=BENCHMARK_SYMBOL,
        leg_card=build_leg_card(compute_leg_pnl(trades)),
        scan_card=build_scan_card(read_json(SCAN_METRICS_PATH, [])),
        backtest_card=build_backtest_card(read_json(BACKTEST_PATH, None)),
        positions_card=build_positions_card(positions),
        trade_count=len(trades),
        trade_rows=build_trade_rows_html(list(reversed(trades))),
        macro_note=html.escape(note),
        **values,
    )


def write_page(page: str) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "index.html").write_text(page, encoding="utf-8")
    # the website reads this file for the ORB statistical-test status (same origin, plain JSON)
    if BACKTEST_PATH.exists():
        shutil.copyfile(BACKTEST_PATH, OUTPUT_DIR / "backtest.json")
    print(f"ORB dashboard written to {OUTPUT_DIR / 'index.html'}")


def run() -> None:
    try:
        client = get_orb_trading_client()
    except ValueError as e:
        print(f"ORB account not connected ({e}) -- writing the 'Not live yet' page.")
        write_page(render_page(None, notice="Not live yet -- ORB account not connected."))
        return
    write_page(render_page(live_account_section(client)))


def main() -> int:
    # never fail the Pages build: the SMA page is in the same artifact and must still deploy
    try:
        run()
    except Exception:
        traceback.print_exc()
        try:
            write_page(render_page(None, notice="Live numbers unavailable -- the last dashboard build hit an error."))
        except Exception:
            traceback.print_exc()
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            (OUTPUT_DIR / "index.html").write_text(
                "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'><title>ORB Bot</title></head><body>"
                "<p class='updated'>ORB dashboard unavailable.</p><div class='stat'><div class='label'>Equity</div>"
                "<div class='value'>N/A</div></div><p><a href='../'>SMA dashboard</a></p></body></html>",
                encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

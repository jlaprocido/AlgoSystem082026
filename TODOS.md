# TODOs

## ORB strategy (src/trading/orb/)

- Ask Greg: FOMC exit timing. The macro carry is sold at 08:45 CT, but the FOMC decision is at 14:00 ET (13:00 CT) -- so on FOMC days the carry exits ~4 hours *before* the release it was bought for. Hold to after 13:00 CT on FOMC days, or keep it as-is (NFP/CPI are 08:30 ET, before the exit)?
- Ask Greg: macro-day exposure intent. His original capped intraday allocation on macro days, but the cap was a no-op (the cap equalled the normal 25%), so it was dropped. Did he mean a smaller size on release days?
- Extend src/data/economic_calendar.py with 2027 NFP/FOMC/CPI dates (the 2026 list ends 2026-12-16; macro_entry warns daily until it's extended).
- After the first live weeks: check real fills against the unit-test assumptions (trailing-stop replace, cancel timing, partial fills) -- none of it has run against the real Alpaca API yet.

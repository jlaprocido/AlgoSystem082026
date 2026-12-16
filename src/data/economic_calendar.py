import datetime as dt

# High-impact US macro release dates for the "orb-macro" leg (src/strategy/orb.py): the session
# BEFORE one of these dates, the strategy carries TQQQ or SQQQ overnight into the release.
#
# Hardcoded on purpose (no API key, nothing to break at 8:45am). The cost is upkeep: the lists
# must be extended every year from the official schedules, or the macro leg silently stops
# trading -- macro_calendar_ends() lets the dashboard and the macro-entry job warn ahead of that.
#
#   NFP  -- Employment Situation, BLS (8:30am ET)        https://www.bls.gov/schedule/
#   CPI  -- Consumer Price Index, BLS (8:30am ET)        https://www.bls.gov/schedule/
#   FOMC -- rate decision, day 2 of the meeting (2pm ET) https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
#
# 2026 dates carried over from the original LeveragedETFOrb repo.

_NFP = [
    dt.date(2026, 1, 9), dt.date(2026, 2, 6), dt.date(2026, 3, 6), dt.date(2026, 4, 3),
    dt.date(2026, 5, 8), dt.date(2026, 6, 5), dt.date(2026, 7, 10), dt.date(2026, 8, 7),
    dt.date(2026, 9, 4), dt.date(2026, 10, 2), dt.date(2026, 11, 6), dt.date(2026, 12, 4),
]

_FOMC = [
    dt.date(2026, 1, 28), dt.date(2026, 3, 18), dt.date(2026, 4, 29), dt.date(2026, 6, 17),
    dt.date(2026, 7, 29), dt.date(2026, 9, 16), dt.date(2026, 10, 28), dt.date(2026, 12, 16),
]

_CPI = [
    dt.date(2026, 1, 15), dt.date(2026, 2, 11), dt.date(2026, 3, 11), dt.date(2026, 4, 10),
    dt.date(2026, 5, 13), dt.date(2026, 6, 10), dt.date(2026, 7, 15), dt.date(2026, 8, 12),
    dt.date(2026, 9, 9), dt.date(2026, 10, 14), dt.date(2026, 11, 10), dt.date(2026, 12, 11),
]

EVENTS: dict[dt.date, list[str]] = {}
for _name, _dates in (("NFP", _NFP), ("FOMC", _FOMC), ("CPI", _CPI)):
    for _d in _dates:
        EVENTS.setdefault(_d, []).append(_name)


def get_events_on(date: dt.date) -> list[str]:
    """Macro releases scheduled on `date`, e.g. ["NFP"], or [] if none."""
    return EVENTS.get(date, [])


def macro_calendar_ends() -> dt.date:
    """Last date the calendar covers -- past this, the macro leg has nothing to trade."""
    return max(EVENTS)

import datetime as dt

# High-impact US macro release dates for the "orb-macro" leg (src/strategy/orb.py): the session
# BEFORE one of these dates, the strategy carries TQQQ or SQQQ overnight into the release.
#
# Hardcoded on purpose (no API key, nothing to break at 8:45am). The cost is upkeep: the lists
# must be extended every year from the official schedules, or the macro leg silently stops
# trading -- macro_calendar_ends() lets the dashboard and the macro-entry job warn ahead of that.
#
#   NFP  -- Employment Situation, BLS (8:30am ET)
#   CPI  -- Consumer Price Index, BLS (8:30am ET)
#   FOMC -- rate decision = last day of each SCHEDULED meeting (statement at 2pm ET)
#
# Coverage: 2020-08-01 through 2027-12-31, so the backtest (tests/orb/, data from 2020-08-03)
# and the live bot read the same calendar.
#
# Past dates are the ACTUAL release dates, not the originally planned ones -- they differ:
#   - The 2025 federal government shutdown (appropriations lapse, Oct 1 - Nov 12, 2025) means
#     BLS never published the October 2025 Employment Situation or October 2025 CPI, and moved
#     the September and November 2025 releases (NFP 2025-11-20 and 2025-12-16, CPI 2025-10-24
#     and 2025-12-18). The January 2026 reports also came out later than the usual pattern
#     (NFP 2026-02-11, CPI 2026-02-13).
#   - The original 2026 list (carried over from the LeveragedETFOrb repo) used planned dates;
#     several actual dates differ (e.g. NFP 2026-07-02 not 07-10, FOMC 2026-12-09 not 12-16).
#   - Unscheduled/emergency FOMC actions (2020-03-03, 2020-03-15, 2020-03-23 notation vote,
#     2020-08-27 notation vote, 2025-08-22 notation vote) are NOT scheduled rate decisions and are
#     left out -- nobody can carry a position into an announcement they didn't know was coming.
#
# Future dates (2027, and the rest of 2026) are the published schedules and can still move.
#
# Sources (retrieved 2026-12-16):
#   NFP past   https://www.bls.gov/bls/news-release/empsit.htm   (archive: one release per link, file
#              name empsit_MMDDYYYY = release date)
#   NFP future https://www.bls.gov/schedule/news_release/empsit.htm
#   CPI past   https://www.bls.gov/bls/news-release/cpi.htm      (archive, cpi_MMDDYYYY)
#   CPI future https://www.bls.gov/schedule/news_release/cpi.htm (Nov 2026 CPI: 2026-12-10)
#   FOMC 2020  https://www.federalreserve.gov/monetarypolicy/fomchistorical2020.htm
#   FOMC 2021-2027 https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm

_NFP = [
    # 2020 (Aug-Dec) -- BLS archive
    dt.date(2020, 8, 7), dt.date(2020, 9, 4), dt.date(2020, 10, 2), dt.date(2020, 11, 6),
    dt.date(2020, 12, 4),
    # 2021 -- BLS archive
    dt.date(2021, 1, 8), dt.date(2021, 2, 5), dt.date(2021, 3, 5), dt.date(2021, 4, 2),
    dt.date(2021, 5, 7), dt.date(2021, 6, 4), dt.date(2021, 7, 2), dt.date(2021, 8, 6),
    dt.date(2021, 9, 3), dt.date(2021, 10, 8), dt.date(2021, 11, 5), dt.date(2021, 12, 3),
    # 2022 -- BLS archive
    dt.date(2022, 1, 7), dt.date(2022, 2, 4), dt.date(2022, 3, 4), dt.date(2022, 4, 1),
    dt.date(2022, 5, 6), dt.date(2022, 6, 3), dt.date(2022, 7, 8), dt.date(2022, 8, 5),
    dt.date(2022, 9, 2), dt.date(2022, 10, 7), dt.date(2022, 11, 4), dt.date(2022, 12, 2),
    # 2023 -- BLS archive
    dt.date(2023, 1, 6), dt.date(2023, 2, 3), dt.date(2023, 3, 10), dt.date(2023, 4, 7),
    dt.date(2023, 5, 5), dt.date(2023, 6, 2), dt.date(2023, 7, 7), dt.date(2023, 8, 4),
    dt.date(2023, 9, 1), dt.date(2023, 10, 6), dt.date(2023, 11, 3), dt.date(2023, 12, 8),
    # 2024 -- BLS archive
    dt.date(2024, 1, 5), dt.date(2024, 2, 2), dt.date(2024, 3, 8), dt.date(2024, 4, 5),
    dt.date(2024, 5, 3), dt.date(2024, 6, 7), dt.date(2024, 7, 5), dt.date(2024, 8, 2),
    dt.date(2024, 9, 6), dt.date(2024, 10, 4), dt.date(2024, 11, 1), dt.date(2024, 12, 6),
    # 2025 -- BLS archive. 11 releases: October 2025 report never published (shutdown);
    # September report moved to 11-20, November report to 12-16
    dt.date(2025, 1, 10), dt.date(2025, 2, 7), dt.date(2025, 3, 7), dt.date(2025, 4, 4),
    dt.date(2025, 5, 2), dt.date(2025, 6, 6), dt.date(2025, 7, 3), dt.date(2025, 8, 1),
    dt.date(2025, 9, 5), dt.date(2025, 11, 20), dt.date(2025, 12, 16),
    # 2026 -- BLS archive (actual dates)
    dt.date(2026, 1, 9), dt.date(2026, 2, 11), dt.date(2026, 3, 6), dt.date(2026, 4, 3),
    dt.date(2026, 5, 8), dt.date(2026, 6, 5), dt.date(2026, 7, 2), dt.date(2026, 8, 7),
    dt.date(2026, 9, 4), dt.date(2026, 10, 2), dt.date(2026, 11, 6), dt.date(2026, 12, 4),
    # 2027 -- BLS schedule (planned)
    dt.date(2027, 1, 8), dt.date(2027, 2, 5), dt.date(2027, 3, 5), dt.date(2027, 4, 2),
    dt.date(2027, 5, 7), dt.date(2027, 6, 4), dt.date(2027, 7, 2), dt.date(2027, 8, 6),
    dt.date(2027, 9, 3), dt.date(2027, 10, 8), dt.date(2027, 11, 5), dt.date(2027, 12, 3),
]

_FOMC = [
    # 2020 (Aug-Dec) -- fomchistorical2020 (scheduled meetings Sep 15-16, Nov 4-5, Dec 15-16)
    dt.date(2020, 9, 16), dt.date(2020, 11, 5), dt.date(2020, 12, 16),
    # 2021 -- fomccalendars
    dt.date(2021, 1, 27), dt.date(2021, 3, 17), dt.date(2021, 4, 28), dt.date(2021, 6, 16),
    dt.date(2021, 7, 28), dt.date(2021, 9, 22), dt.date(2021, 11, 3), dt.date(2021, 12, 15),
    # 2022 -- fomccalendars
    dt.date(2022, 1, 26), dt.date(2022, 3, 16), dt.date(2022, 5, 4), dt.date(2022, 6, 15),
    dt.date(2022, 7, 27), dt.date(2022, 9, 21), dt.date(2022, 11, 2), dt.date(2022, 12, 14),
    # 2023 -- fomccalendars
    dt.date(2023, 2, 1), dt.date(2023, 3, 22), dt.date(2023, 5, 3), dt.date(2023, 6, 14),
    dt.date(2023, 7, 26), dt.date(2023, 9, 20), dt.date(2023, 11, 1), dt.date(2023, 12, 13),
    # 2024 -- fomccalendars
    dt.date(2024, 1, 31), dt.date(2024, 3, 20), dt.date(2024, 5, 1), dt.date(2024, 6, 12),
    dt.date(2024, 7, 31), dt.date(2024, 9, 18), dt.date(2024, 11, 7), dt.date(2024, 12, 18),
    # 2025 -- fomccalendars
    dt.date(2025, 1, 29), dt.date(2025, 3, 19), dt.date(2025, 5, 7), dt.date(2025, 6, 18),
    dt.date(2025, 7, 30), dt.date(2025, 9, 17), dt.date(2025, 10, 29), dt.date(2025, 12, 10),
    # 2026 -- fomccalendars
    dt.date(2026, 1, 28), dt.date(2026, 3, 18), dt.date(2026, 4, 29), dt.date(2026, 6, 17),
    dt.date(2026, 7, 29), dt.date(2026, 9, 16), dt.date(2026, 10, 28), dt.date(2026, 12, 9),
    # 2027 -- fomccalendars (tentative). The Oct 26-27 meeting is also labeled a "Monetary Policy
    # Strategy Meeting"; it's one of the eight scheduled meetings so it stays in. No December
    # meeting is scheduled in 2027 (the last one is Nov 16-17).
    dt.date(2027, 1, 27), dt.date(2027, 3, 17), dt.date(2027, 4, 28), dt.date(2027, 6, 9),
    dt.date(2027, 7, 28), dt.date(2027, 9, 15), dt.date(2027, 10, 27), dt.date(2027, 11, 17),
]

_CPI = [
    # 2020 (Aug-Dec) -- BLS archive
    dt.date(2020, 8, 12), dt.date(2020, 9, 11), dt.date(2020, 10, 13), dt.date(2020, 11, 12),
    dt.date(2020, 12, 10),
    # 2021 -- BLS archive
    dt.date(2021, 1, 13), dt.date(2021, 2, 10), dt.date(2021, 3, 10), dt.date(2021, 4, 13),
    dt.date(2021, 5, 12), dt.date(2021, 6, 10), dt.date(2021, 7, 13), dt.date(2021, 8, 11),
    dt.date(2021, 9, 14), dt.date(2021, 10, 13), dt.date(2021, 11, 10), dt.date(2021, 12, 10),
    # 2022 -- BLS archive
    dt.date(2022, 1, 12), dt.date(2022, 2, 10), dt.date(2022, 3, 10), dt.date(2022, 4, 12),
    dt.date(2022, 5, 11), dt.date(2022, 6, 10), dt.date(2022, 7, 13), dt.date(2022, 8, 10),
    dt.date(2022, 9, 13), dt.date(2022, 10, 13), dt.date(2022, 11, 10), dt.date(2022, 12, 13),
    # 2023 -- BLS archive
    dt.date(2023, 1, 12), dt.date(2023, 2, 14), dt.date(2023, 3, 14), dt.date(2023, 4, 12),
    dt.date(2023, 5, 10), dt.date(2023, 6, 13), dt.date(2023, 7, 12), dt.date(2023, 8, 10),
    dt.date(2023, 9, 13), dt.date(2023, 10, 12), dt.date(2023, 11, 14), dt.date(2023, 12, 12),
    # 2024 -- BLS archive
    dt.date(2024, 1, 11), dt.date(2024, 2, 13), dt.date(2024, 3, 12), dt.date(2024, 4, 10),
    dt.date(2024, 5, 15), dt.date(2024, 6, 12), dt.date(2024, 7, 11), dt.date(2024, 8, 14),
    dt.date(2024, 9, 11), dt.date(2024, 10, 10), dt.date(2024, 11, 13), dt.date(2024, 12, 11),
    # 2025 -- BLS archive. 11 releases: October 2025 CPI never published (shutdown);
    # September CPI moved to 10-24, November CPI to 12-18
    dt.date(2025, 1, 15), dt.date(2025, 2, 12), dt.date(2025, 3, 12), dt.date(2025, 4, 10),
    dt.date(2025, 5, 13), dt.date(2025, 6, 11), dt.date(2025, 7, 15), dt.date(2025, 8, 12),
    dt.date(2025, 9, 11), dt.date(2025, 10, 24), dt.date(2025, 12, 18),
    # 2026 -- BLS archive (Jan-Nov) + schedule (Dec 10)
    dt.date(2026, 1, 13), dt.date(2026, 2, 13), dt.date(2026, 3, 11), dt.date(2026, 4, 10),
    dt.date(2026, 5, 12), dt.date(2026, 6, 10), dt.date(2026, 7, 14), dt.date(2026, 8, 12),
    dt.date(2026, 9, 11), dt.date(2026, 10, 14), dt.date(2026, 11, 10), dt.date(2026, 12, 10),
    # 2027 -- BLS schedule (planned)
    dt.date(2027, 1, 13), dt.date(2027, 2, 11), dt.date(2027, 3, 10), dt.date(2027, 4, 13),
    dt.date(2027, 5, 12), dt.date(2027, 6, 10), dt.date(2027, 7, 14), dt.date(2027, 8, 11),
    dt.date(2027, 9, 14), dt.date(2027, 10, 14), dt.date(2027, 11, 10), dt.date(2027, 12, 10),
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

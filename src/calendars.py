"""Holiday calendars and business-day adjustment conventions.

Supports Indian (IN_MUMBAI / IN_RBI_BANK), US (US_NY), UK (UK_LON),
Eurozone (TARGET), and WEEKEND_ONLY calendars, plus arbitrary custom holidays
injected at runtime via TermSheet configuration.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from typing import Iterable


class BusinessDayConvention(str, Enum):
    UNADJUSTED = "unadjusted"
    FOLLOWING = "following"
    MODIFIED_FOLLOWING = "modified_following"
    PRECEDING = "preceding"
    MODIFIED_PRECEDING = "modified_preceding"


class WeekendRule(str, Enum):
    SAT_SUN = "sat_sun"          # Standard Sat + Sun closed (CCIL/FIMMDA/SIFMA/TARGET)
    RBI_2_4_SAT = "rbi_2_4_sat"  # Indian bank rule: Sun + 2nd & 4th Saturdays closed
    NONE = "none"                # Every calendar day is a business day (for testing)


def gregorian_easter(year: int) -> date:
    """Compute Easter Sunday for any Gregorian year (Meeus/Jones/Butcher algorithm)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-indexed) occurrence of `weekday` (0=Mon..6=Sun) in month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of `weekday` (0=Mon..6=Sun) in month."""
    last_day = date(year, month, monthrange(year, month)[1])
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _observed_us(d: date) -> date:
    """US Federal observed rule: Sat -> Fri, Sun -> Mon."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _observed_uk(d: date) -> date:
    """UK substitute day rule: Sat/Sun -> next Monday (or Tuesday if Mon also taken)."""
    if d.weekday() == 5:
        return d + timedelta(days=2)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


# Known Indian lunar / festival holidays (Mumbai RBI / CCIL / NSE-WDM) for 2023-2028.
# Fixed national/state holidays (Jan 26, May 1, Aug 15, Oct 2, Dec 25) and Good Friday
# are generated algorithmically for ANY year.
_INDIA_MOVABLE_HOLIDAYS: frozenset[date] = frozenset({
    # 2023
    date(2023, 3, 7), date(2023, 3, 22), date(2023, 3, 30), date(2023, 4, 4),
    date(2023, 4, 14), date(2023, 4, 22), date(2023, 5, 5), date(2023, 6, 29),
    date(2023, 7, 29), date(2023, 8, 16), date(2023, 9, 19), date(2023, 9, 28),
    date(2023, 10, 24), date(2023, 11, 14), date(2023, 11, 27),
    # 2024
    date(2024, 3, 8), date(2024, 3, 25), date(2024, 4, 9), date(2024, 4, 11),
    date(2024, 4, 17), date(2024, 5, 23), date(2024, 6, 17), date(2024, 7, 17),
    date(2024, 9, 16), date(2024, 11, 1), date(2024, 11, 15),
    # 2025
    date(2025, 2, 26), date(2025, 3, 14), date(2025, 3, 31), date(2025, 4, 10),
    date(2025, 4, 14), date(2025, 5, 12), date(2025, 6, 7), date(2025, 8, 27),
    date(2025, 10, 21), date(2025, 10, 22), date(2025, 11, 5),
    # 2026
    date(2026, 3, 3), date(2026, 3, 20), date(2026, 3, 26), date(2026, 3, 31),
    date(2026, 4, 14), date(2026, 5, 1), date(2026, 5, 27), date(2026, 6, 26),
    date(2026, 9, 14), date(2026, 10, 20), date(2026, 11, 8), date(2026, 11, 24),
    # 2027
    date(2027, 3, 10), date(2027, 3, 22), date(2027, 4, 14), date(2027, 4, 15),
    date(2027, 5, 17), date(2027, 6, 16), date(2027, 9, 4), date(2027, 10, 11),
    date(2027, 10, 29), date(2027, 11, 14),
    # 2028
    date(2028, 2, 28), date(2028, 3, 11), date(2028, 4, 14), date(2028, 5, 5),
    date(2028, 6, 5), date(2028, 10, 17), date(2028, 11, 2),
})


def _india_year_holidays(year: int) -> set[date]:
    easter = gregorian_easter(year)
    holidays = {
        date(year, 1, 26),              # Republic Day
        easter - timedelta(days=2),     # Good Friday
        date(year, 5, 1),               # Maharashtra Din
        date(year, 8, 15),              # Independence Day
        date(year, 10, 2),              # Mahatma Gandhi Jayanti
        date(year, 12, 25),             # Christmas
    }
    return holidays


def _us_ny_year_holidays(year: int) -> set[date]:
    easter = gregorian_easter(year)
    holidays = {
        _observed_us(date(year, 1, 1)),         # New Year's Day
        _nth_weekday(year, 1, 0, 3),            # MLK Day (3rd Mon Jan)
        _nth_weekday(year, 2, 0, 3),            # Presidents' Day (3rd Mon Feb)
        easter - timedelta(days=2),             # Good Friday (SIFMA bond market)
        _last_weekday(year, 5, 0),              # Memorial Day (last Mon May)
        _observed_us(date(year, 7, 4)),         # Independence Day
        _nth_weekday(year, 9, 0, 1),            # Labor Day (1st Mon Sep)
        _nth_weekday(year, 10, 0, 2),           # Columbus Day (2nd Mon Oct)
        _observed_us(date(year, 11, 11)),       # Veterans Day
        _nth_weekday(year, 11, 3, 4),           # Thanksgiving (4th Thu Nov)
        _observed_us(date(year, 12, 25)),       # Christmas
    }
    if year >= 2021:
        holidays.add(_observed_us(date(year, 6, 19)))  # Juneteenth
    return holidays


def _uk_lon_year_holidays(year: int) -> set[date]:
    easter = gregorian_easter(year)
    xmas = date(year, 12, 25)
    boxing = date(year, 12, 26)
    if xmas.weekday() == 5:  # Sat -> Mon Dec 27, Boxing Sun -> Tue Dec 28
        xmas_obs, boxing_obs = date(year, 12, 27), date(year, 12, 28)
    elif xmas.weekday() == 6:  # Sun -> Mon Dec 26 (Boxing), Tue Dec 27 (Xmas sub)
        xmas_obs, boxing_obs = date(year, 12, 27), date(year, 12, 26)
    elif boxing.weekday() == 5:  # Fri Xmas, Sat Boxing -> Mon Dec 28
        xmas_obs, boxing_obs = xmas, date(year, 12, 28)
    else:
        xmas_obs, boxing_obs = xmas, boxing

    return {
        _observed_uk(date(year, 1, 1)),    # New Year's Day
        easter - timedelta(days=2),        # Good Friday
        easter + timedelta(days=1),        # Easter Monday
        _nth_weekday(year, 5, 0, 1),       # Early May bank holiday
        _last_weekday(year, 5, 0),         # Spring bank holiday
        _last_weekday(year, 8, 0),         # Summer bank holiday
        xmas_obs,
        boxing_obs,
    }


def _target_year_holidays(year: int) -> set[date]:
    easter = gregorian_easter(year)
    return {
        date(year, 1, 1),                  # New Year's Day
        easter - timedelta(days=2),        # Good Friday
        easter + timedelta(days=1),        # Easter Monday
        date(year, 5, 1),                  # Labour Day
        date(year, 12, 25),                # Christmas Day
        date(year, 12, 26),                # St. Stephen's / Boxing Day
    }


_RULE_GENERATORS = {
    "IN_MUMBAI": _india_year_holidays,
    "IN_RBI_BANK": _india_year_holidays,
    "US_NY": _us_ny_year_holidays,
    "UK_LON": _uk_lon_year_holidays,
    "TARGET": _target_year_holidays,
    "WEEKEND_ONLY": lambda _y: set(),
}


@dataclass(frozen=True)
class HolidayCalendar:
    """Deterministic business-day calendar with algorithmic + explicit holidays."""

    name: str
    weekend_rule: WeekendRule = WeekendRule.SAT_SUN
    static_holidays: frozenset[date] = field(default_factory=frozenset)
    custom_holidays: frozenset[date] = field(default_factory=frozenset)
    year_generator_key: str = "WEEKEND_ONLY"

    def is_weekend(self, d: date) -> bool:
        wd = d.weekday()
        if self.weekend_rule == WeekendRule.NONE:
            return False
        if self.weekend_rule == WeekendRule.SAT_SUN:
            return wd >= 5
        if self.weekend_rule == WeekendRule.RBI_2_4_SAT:
            if wd == 6:
                return True
            if wd == 5:
                sat_index = (d.day - 1) // 7 + 1
                return sat_index in (2, 4)
            return False
        raise ValueError(f"Unsupported weekend rule: {self.weekend_rule}")

    def is_holiday(self, d: date) -> bool:
        if d in self.custom_holidays or d in self.static_holidays:
            return True
        gen = _RULE_GENERATORS.get(self.year_generator_key)
        if gen is not None and d in gen(d.year):
            return True
        return False

    def is_business_day(self, d: date) -> bool:
        return not self.is_weekend(d) and not self.is_holiday(d)

    def adjust(self, d: date, convention: BusinessDayConvention | str) -> date:
        """Adjust a date according to the specified business-day convention."""
        conv = (
            convention
            if isinstance(convention, BusinessDayConvention)
            else BusinessDayConvention(convention)
        )
        if conv == BusinessDayConvention.UNADJUSTED or self.is_business_day(d):
            return d

        if conv == BusinessDayConvention.FOLLOWING:
            cur = d
            while not self.is_business_day(cur):
                cur += timedelta(days=1)
            return cur

        if conv == BusinessDayConvention.PRECEDING:
            cur = d
            while not self.is_business_day(cur):
                cur -= timedelta(days=1)
            return cur

        if conv == BusinessDayConvention.MODIFIED_FOLLOWING:
            cur = d
            while not self.is_business_day(cur):
                cur += timedelta(days=1)
            if cur.month != d.month:
                cur = d
                while not self.is_business_day(cur):
                    cur -= timedelta(days=1)
            return cur

        if conv == BusinessDayConvention.MODIFIED_PRECEDING:
            cur = d
            while not self.is_business_day(cur):
                cur -= timedelta(days=1)
            if cur.month != d.month:
                cur = d
                while not self.is_business_day(cur):
                    cur += timedelta(days=1)
            return cur

        raise ValueError(f"Unsupported business-day convention: {conv}")

    def add_business_days(self, d: date, offset: int) -> date:
        """Shift date by `offset` business days (positive, negative, or zero)."""
        if offset == 0:
            return d
        step = 1 if offset > 0 else -1
        remaining = abs(offset)
        cur = d
        while remaining > 0:
            cur += timedelta(days=step)
            if self.is_business_day(cur):
                remaining -= 1
        return cur

    def holidays_in_year(self, year: int) -> list[date]:
        """Return sorted list of non-weekend holidays for inspection."""
        gen = _RULE_GENERATORS.get(self.year_generator_key)
        all_h = set(gen(year)) if gen else set()
        all_h.update(h for h in self.static_holidays if h.year == year)
        all_h.update(h for h in self.custom_holidays if h.year == year)
        return sorted(all_h)


def last_day_of_month(year: int, month: int) -> date:
    return date(year, month, monthrange(year, month)[1])


def is_end_of_month(d: date) -> bool:
    return d.day == monthrange(d.year, d.month)[1]


def add_months(anchor: date, months: int, end_of_month: bool = False) -> date:
    """Shift `anchor` by `months` calendar months without EOM drift.

    If `end_of_month` is True and `anchor` is the last day of its month,
    the resulting date snaps to the last day of the target month.
    """
    total_months = anchor.year * 12 + (anchor.month - 1) + months
    target_year, zero_based_month = divmod(total_months, 12)
    target_month = zero_based_month + 1
    max_day = monthrange(target_year, target_month)[1]
    if end_of_month and is_end_of_month(anchor):
        target_day = max_day
    else:
        target_day = min(anchor.day, max_day)
    return date(target_year, target_month, target_day)


KNOWN_CALENDARS: dict[str, HolidayCalendar] = {
    "IN_MUMBAI": HolidayCalendar(
        name="IN_MUMBAI",
        weekend_rule=WeekendRule.SAT_SUN,
        static_holidays=_INDIA_MOVABLE_HOLIDAYS,
        year_generator_key="IN_MUMBAI",
    ),
    "IN_RBI_BANK": HolidayCalendar(
        name="IN_RBI_BANK",
        weekend_rule=WeekendRule.RBI_2_4_SAT,
        static_holidays=_INDIA_MOVABLE_HOLIDAYS,
        year_generator_key="IN_RBI_BANK",
    ),
    "US_NY": HolidayCalendar(
        name="US_NY",
        weekend_rule=WeekendRule.SAT_SUN,
        year_generator_key="US_NY",
    ),
    "UK_LON": HolidayCalendar(
        name="UK_LON",
        weekend_rule=WeekendRule.SAT_SUN,
        year_generator_key="UK_LON",
    ),
    "TARGET": HolidayCalendar(
        name="TARGET",
        weekend_rule=WeekendRule.SAT_SUN,
        year_generator_key="TARGET",
    ),
    "WEEKEND_ONLY": HolidayCalendar(
        name="WEEKEND_ONLY",
        weekend_rule=WeekendRule.SAT_SUN,
        year_generator_key="WEEKEND_ONLY",
    ),
}


def get_calendar(
    name: str,
    custom_holidays: Iterable[date] = (),
) -> HolidayCalendar:
    """Resolve a named calendar, optionally layering custom holidays."""
    key = name.upper()
    if key not in KNOWN_CALENDARS:
        valid = ", ".join(sorted(KNOWN_CALENDARS))
        raise ValueError(f"Unknown calendar '{name}'. Valid options: {valid}")
    base = KNOWN_CALENDARS[key]
    extra = frozenset(custom_holidays)
    if not extra:
        return base
    return HolidayCalendar(
        name=base.name,
        weekend_rule=base.weekend_rule,
        static_holidays=base.static_holidays,
        custom_holidays=base.custom_holidays | extra,
        year_generator_key=base.year_generator_key,
    )

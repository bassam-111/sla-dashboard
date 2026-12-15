"""Business-hours calendars for the SLA clock.

By default the SLA clock runs around the clock (``ALWAYS_ON``): a 4-hour
target means 4 wall-clock hours. A ``BusinessCalendar`` makes the clock
run only during working hours on working days, skipping holidays, which
is how most support SLAs are written:

    cal = BusinessCalendar.from_strings("09:00-17:00", "mon-fri")
    cal.add_hours(datetime(2026, 10, 30, 16, 0), 4)
    # Friday 16:00 + 4 business hours = Monday 12:00
    # (1 hour on Friday, 3 hours on Monday morning)

A ticket created outside business hours starts its clock at the next
opening. A deadline that lands exactly on closing time stays there
rather than rolling to the next morning.

Times are naive local times, like the ticket timestamps.
"""

from datetime import date, datetime, time, timedelta

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKDAY_FULL = ("monday", "tuesday", "wednesday", "thursday", "friday",
                "saturday", "sunday")


class AlwaysOn:
    """The 24/7 clock: every hour counts."""

    is_business_hours = False

    def add_hours(self, start, hours):
        return start + timedelta(hours=hours)

    def describe(self):
        return "24/7 (every hour counts)"


ALWAYS_ON = AlwaysOn()


class BusinessCalendar:
    """Working hours on working days, minus holidays."""

    is_business_hours = True

    def __init__(self, start=time(9, 0), end=time(17, 0),
                 workdays=frozenset(range(5)), holidays=()):
        if not start < end:
            raise ValueError(
                f"business hours must start before they end "
                f"(got {start:%H:%M}-{end:%H:%M}; overnight shifts are not "
                f"supported)")
        workdays = frozenset(workdays)
        if not workdays:
            raise ValueError("at least one working day is required")
        if not workdays <= set(range(7)):
            raise ValueError(f"invalid weekday numbers: {sorted(workdays)}")
        self.start = start
        self.end = end
        self.workdays = workdays
        self.holidays = frozenset(holidays)

    # --- construction from user input ------------------------------------

    @classmethod
    def from_strings(cls, hours="09:00-17:00", workdays="mon-fri",
                     holidays=""):
        """Build a calendar from CLI/env-var style strings.

        hours:    'HH:MM-HH:MM'
        workdays: 'mon-fri', 'sun-thu', 'mon,wed,fri' or a mix 'mon-wed,sat'
        holidays: comma-separated 'YYYY-MM-DD' dates (may be empty)
        """
        start, end = parse_hours(hours)
        return cls(start, end, parse_workdays(workdays),
                   parse_holidays(holidays))

    # --- core arithmetic --------------------------------------------------

    def is_working_day(self, day):
        return day.weekday() in self.workdays and day not in self.holidays

    def next_open(self, moment):
        """The first moment >= ``moment`` when the clock is running."""
        day = moment.date()
        if self.is_working_day(day):
            if moment.time() < self.start:
                return datetime.combine(day, self.start)
            if moment.time() < self.end:
                return moment
        # Closed for the rest of this day: find the next working day.
        # Holidays are a finite set, so this terminates.
        day += timedelta(days=1)
        while not self.is_working_day(day):
            day += timedelta(days=1)
        return datetime.combine(day, self.start)

    def add_hours(self, start, hours):
        """The moment ``hours`` business hours after ``start``."""
        remaining = timedelta(hours=hours)
        if remaining <= timedelta(0):
            return start
        moment = start
        while True:
            moment = self.next_open(moment)
            closing = datetime.combine(moment.date(), self.end)
            available = closing - moment
            if remaining <= available:
                return moment + remaining
            remaining -= available
            moment = closing

    # --- display ----------------------------------------------------------

    def describe(self):
        days = _describe_workdays(self.workdays)
        text = f"business hours {days} {self.start:%H:%M}-{self.end:%H:%M}"
        if self.holidays:
            n = len(self.holidays)
            text += f", {n} holiday{'s' if n != 1 else ''} excluded"
        return text


def calendar_from_options(hours=None, workdays=None, holidays=None):
    """Pick the SLA clock from optional user settings.

    No ``hours`` -> ``ALWAYS_ON`` (24/7). With ``hours``, a
    ``BusinessCalendar``; ``workdays`` defaults to Mon-Fri. Giving
    ``workdays`` or ``holidays`` without ``hours`` is an error rather than
    being silently ignored.
    """
    hours = (hours or "").strip()
    workdays = (workdays or "").strip()
    holidays = (holidays or "").strip()
    if not hours:
        if workdays or holidays:
            raise ValueError(
                "workdays/holidays only apply with business hours; "
                "set business hours too (e.g. '09:00-17:00')")
        return ALWAYS_ON
    return BusinessCalendar.from_strings(hours, workdays or "mon-fri",
                                         holidays)


def parse_hours(value):
    """'09:00-17:00' -> (time(9, 0), time(17, 0))."""
    try:
        start_s, end_s = (part.strip() for part in str(value).split("-"))
        start = datetime.strptime(start_s, "%H:%M").time()
        end = datetime.strptime(end_s, "%H:%M").time()
    except ValueError:
        raise ValueError(
            f"invalid business hours {value!r} (expected 'HH:MM-HH:MM', "
            f"e.g. '09:00-17:00')") from None
    return start, end


def parse_workdays(value):
    """'mon-fri' / 'sun-thu' / 'mon,wed,fri' -> set of weekday numbers."""
    days = set()
    for part in str(value).lower().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            first, last = (_weekday(p) for p in part.split("-", 1))
            i = first
            days.add(i)
            while i != last:  # wraps around the week, so 'sun-thu' works
                i = (i + 1) % 7
                days.add(i)
        else:
            days.add(_weekday(part))
    if not days:
        raise ValueError(f"invalid workdays {value!r} (e.g. 'mon-fri')")
    return days


def parse_holidays(value):
    """'2026-12-25, 2026-12-26' -> {date(...), date(...)}; '' -> empty set."""
    holidays = set()
    for part in str(value or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            holidays.add(date.fromisoformat(part))
        except ValueError:
            raise ValueError(
                f"invalid holiday {part!r} (expected 'YYYY-MM-DD')") from None
    return holidays


def _weekday(name):
    key = name.strip().lower()
    if key in WEEKDAYS:
        return WEEKDAYS.index(key)
    if key in WEEKDAY_FULL:
        return WEEKDAY_FULL.index(key)
    raise ValueError(
        f"invalid weekday {name.strip()!r} (use {', '.join(WEEKDAYS)})")


def _describe_workdays(workdays):
    """{0,1,2,3,4} -> 'Mon-Fri'; {0,2,4} -> 'Mon, Wed, Fri'."""
    ordered = sorted(workdays)
    names = [WEEKDAYS[d].capitalize() for d in ordered]
    contiguous = ordered == list(range(ordered[0], ordered[-1] + 1))
    if contiguous and len(ordered) > 2:
        return f"{names[0]}-{names[-1]}"
    return ", ".join(names)

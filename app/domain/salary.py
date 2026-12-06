import calendar
from datetime import date

DEFAULT_TIMEZONE = "Africa/Lagos"


def salary_date_in(year: int, month: int, day: int) -> date:
    """The salary day in a given month, moved back to the month's last day when it is shorter (31 -> Feb 28)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def next_salary_date(day: int, today: date) -> date:
    if not 1 <= day <= 31:
        raise ValueError("Salary day must be between 1 and 31")
    candidate = salary_date_in(today.year, today.month, day)
    if candidate >= today:
        return candidate
    year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return salary_date_in(year, month, day)

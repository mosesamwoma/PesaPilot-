from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NAIROBI = ZoneInfo("Africa/Nairobi")


def now_nairobi(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(NAIROBI)


def day_start(value: datetime) -> datetime:
    local = value.astimezone(NAIROBI)
    return datetime(local.year, local.month, local.day, tzinfo=NAIROBI)


def week_start(now: datetime | None = None) -> datetime:
    today = day_start(now_nairobi(now))
    return today - timedelta(days=today.weekday())


def month_start(now: datetime | None = None) -> datetime:
    local = now_nairobi(now)
    return datetime(local.year, local.month, 1, tzinfo=NAIROBI)


def next_month_start(now: datetime | None = None) -> datetime:
    start = month_start(now)
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return datetime(year, month, 1, tzinfo=NAIROBI)


def last_full_week(now: datetime | None = None) -> tuple[datetime, datetime]:
    this_week = week_start(now)
    return this_week - timedelta(days=7), this_week


def period_bounds(period: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    if period == "weekly":
        start = week_start(now)
        return start, start + timedelta(days=7)
    if period == "monthly":
        return month_start(now), next_month_start(now)
    raise ValueError("unknown period")


def window_for(kind: str, days: int | None = None, now: datetime | None = None) -> tuple[datetime, datetime, str]:
    local = now_nairobi(now)
    end = local + timedelta(minutes=1)
    if kind == "today":
        return day_start(local), end, "today"
    if kind == "week":
        return local - timedelta(days=7), end, "the last 7 days"
    if kind == "month":
        return month_start(local), end, "this month"
    if kind == "days" and days:
        return local - timedelta(days=days), end, f"the last {days} days"
    raise ValueError("unknown window")


def period_label(start: datetime) -> date:
    return start.date()

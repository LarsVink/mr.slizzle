"""Time helpers. Everything in the database is naive UTC; the user lives in settings.timezone."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def is_valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def to_local(dt_utc: datetime, tz: str) -> datetime:
    """Naive UTC -> aware local time."""
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(get_zone(tz))


def to_utc(dt_local: datetime, tz: str) -> datetime:
    """Local time (naive means 'in tz', aware is converted) -> naive UTC."""
    if dt_local.tzinfo is None:
        dt_local = dt_local.replace(tzinfo=get_zone(tz))
    return dt_local.astimezone(timezone.utc).replace(tzinfo=None)


def local_now(tz: str) -> datetime:
    return to_local(utcnow(), tz)


def local_today(tz: str) -> date:
    return local_now(tz).date()


def parse_hhmm(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def local_dt(day: date, at: time, tz: str) -> datetime:
    """Aware local datetime for a local date and clock time."""
    return datetime.combine(day, at).replace(tzinfo=get_zone(tz))


def in_quiet_hours(dt_utc: datetime, tz: str, quiet_start: str, quiet_end: str) -> bool:
    """True when dt_utc falls inside the quiet window, which may wrap past midnight."""
    local_time = to_local(dt_utc, tz).time()
    start, end = parse_hhmm(quiet_start), parse_hhmm(quiet_end)
    if start == end:
        return False
    if start < end:
        return start <= local_time < end
    return local_time >= start or local_time < end


def next_quiet_end(dt_utc: datetime, tz: str, quiet_end: str) -> datetime:
    """The next time (naive UTC) the quiet window ends, at or after dt_utc."""
    local = to_local(dt_utc, tz)
    candidate = local_dt(local.date(), parse_hhmm(quiet_end), tz)
    if candidate <= local:
        candidate = local_dt(local.date() + timedelta(days=1), parse_hhmm(quiet_end), tz)
    return to_utc(candidate, tz)


def next_quiet_start(dt_utc: datetime, tz: str, quiet_start: str) -> datetime:
    """The next time (naive UTC) the quiet window starts, after dt_utc."""
    local = to_local(dt_utc, tz)
    candidate = local_dt(local.date(), parse_hhmm(quiet_start), tz)
    if candidate <= local:
        candidate = local_dt(local.date() + timedelta(days=1), parse_hhmm(quiet_start), tz)
    return to_utc(candidate, tz)


def parse_user_datetime(value: str, tz: str) -> datetime:
    """Parse an ISO 8601 date-time given by Claude. Naive values are local time. Returns naive UTC."""
    value = value.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(value)
    return to_utc(dt, tz)


def fmt_local(dt_utc: datetime | None, tz: str, with_date: bool = True) -> str:
    if dt_utc is None:
        return "-"
    local = to_local(dt_utc, tz)
    return local.strftime("%a %Y-%m-%d %H:%M") if with_date else local.strftime("%H:%M")


def days_between(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 86400.0

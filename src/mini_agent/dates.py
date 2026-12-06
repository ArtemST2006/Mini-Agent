"""Даты календаря и расписания в часовом поясе владельца."""

from datetime import date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError(f"Укажите часовой пояс IANA, например Europe/Samara: {name}") from error


def parse_timestamp(value: str, zone: tzinfo) -> datetime:
    if "T" not in value and " " not in value:
        raise ValueError("Укажите дату и время: 2026-12-10T09:00:00+04:00")
    timestamp = datetime.fromisoformat(value)
    return timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=zone)


def calendar_window(
    start: str, days: int, zone: tzinfo, *, max_days: int
) -> tuple[datetime, datetime]:
    if not 1 <= days <= max_days:
        raise ValueError(f"Период календаря должен быть от 1 до {max_days} дней")
    day = date.fromisoformat(start) if start else datetime.now(zone).date()
    return (
        datetime.combine(day, time.min, tzinfo=zone),
        datetime.combine(day + timedelta(days=days), time.min, tzinfo=zone),
    )


def calendar_timestamp(value: date | datetime, zone: tzinfo) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)
    return datetime.combine(value, time.min, tzinfo=zone)

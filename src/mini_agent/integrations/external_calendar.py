"""Чтение опубликованных расписаний в формате iCalendar."""

from datetime import datetime, tzinfo

from icalendar import Calendar
from recurring_ical_events import of

from mini_agent.dates import calendar_timestamp, calendar_window
from mini_agent.http import http_open, read_body, validate_http_url
from mini_agent.integrations.http import REQUEST_TIMEOUT, USER_AGENT


class ExternalCalendar:
    def __init__(self, source_url: str, zone: tzinfo) -> None:
        self.source_url = source_url
        self.zone = zone

    def events(self, date: str = "", days: int = 30) -> dict:
        if not self.source_url:
            raise ValueError("Задайте публичный ICS-URL в integrations.external_calendar_url")
        start, end = calendar_window(date, days, self.zone, max_days=90)
        url = validate_http_url(self.source_url)
        with http_open(
            url,
            method="GET",
            timeout=REQUEST_TIMEOUT,
            headers={"Accept": "text/calendar", "User-Agent": USER_AGENT},
        ) as response:
            payload = read_body(response)
        try:
            calendar = Calendar.from_ical(payload)
            occurrences = of(calendar).between(start, end)
            events = sorted(
                (event for event in occurrences if event.get("STATUS") != "CANCELLED"),
                key=lambda event: calendar_timestamp(event.decoded("DTSTART"), self.zone),
            )
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError("Источник вернул некорректный календарь iCalendar") from error

        return {
            "calendar": str(calendar.get("X-WR-CALNAME", "Внешний календарь")),
            "source": url,
            "timezone": str(self.zone),
            "more_events": len(events) > 10,
            "events": [self._event(event) for event in events[:10]],
        }

    def _event(self, event) -> dict:
        start = event.decoded("DTSTART")
        end = event.decoded("DTEND", None)
        return {
            "title": str(event.get("SUMMARY", "Без названия")),
            "start": self._format(start),
            "end": self._format(end) if end else None,
            "location": str(event.get("LOCATION", "")),
        }

    def _format(self, value) -> str:
        if isinstance(value, datetime):
            return calendar_timestamp(value, self.zone).isoformat()
        return value.isoformat()

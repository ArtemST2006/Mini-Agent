"""События личного календаря через Google Calendar API."""

import time
from datetime import tzinfo
from threading import Lock
from urllib.parse import quote

from mini_agent.config.schema import CalendarSettings
from mini_agent.dates import calendar_window
from mini_agent.http import http_open, read_json
from mini_agent.integrations.http import REQUEST_TIMEOUT, get_json


class PersonalCalendar:
    def __init__(self, settings: CalendarSettings, zone: tzinfo) -> None:
        self.settings = settings
        self.zone = zone
        self.access_token = ""
        self.expires_at = 0.0
        self.lock = Lock()

    def events(self, date: str = "", days: int = 1) -> dict:
        if not self.settings.calendar_id:
            raise ValueError("Задайте ID календаря в integrations.calendar.id")
        start, end = calendar_window(date, days, self.zone, max_days=31)
        token = self._bearer()
        calendar_id = quote(self.settings.calendar_id, safe="")
        data = get_json(
            f"https://www.googleapis.com/calendar/v3/calendars/{calendar_id}/events",
            {
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeZone": str(self.zone),
                "maxResults": 10,
            },
            {"Authorization": f"Bearer {token}"},
        )
        return {
            "calendar": data.get("summary", self.settings.calendar_id),
            "timezone": str(self.zone),
            "more_events": bool(data.get("nextPageToken")),
            "events": [
                {
                    "title": event.get("summary", "Без названия"),
                    "start": event["start"],
                    "end": event["end"],
                    "location": event.get("location", ""),
                    "url": event.get("htmlLink", ""),
                }
                for event in data.get("items", [])
            ],
        }

    def _bearer(self) -> str:
        settings = self.settings
        if not settings.refresh_token:
            if not settings.access_token:
                raise ValueError("Задайте MINI_AGENT_GOOGLE_ACCESS_TOKEN или OAuth Google")
            return settings.access_token
        if not settings.client_id or not settings.client_secret:
            raise ValueError(
                "Задайте MINI_AGENT_GOOGLE_CLIENT_ID и MINI_AGENT_GOOGLE_CLIENT_SECRET"
            )
        with self.lock:
            if time.monotonic() >= self.expires_at:
                with http_open(
                    "https://oauth2.googleapis.com/token",
                    timeout=REQUEST_TIMEOUT,
                    form={
                        "grant_type": "refresh_token",
                        "client_id": settings.client_id,
                        "client_secret": settings.client_secret,
                        "refresh_token": settings.refresh_token,
                    },
                ) as response:
                    data = read_json(response)
                self.access_token = data.get("access_token", "")
                if not self.access_token:
                    raise RuntimeError("Google OAuth не вернул токен доступа")
                self.expires_at = time.monotonic() + max(int(data.get("expires_in", 3600)) - 60, 1)
            return self.access_token

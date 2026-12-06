import asyncio
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from mini_agent.app import build_app
from mini_agent.cli.entry import main
from mini_agent.config.schema import CalendarSettings, IntegrationSettings, Settings
from mini_agent.contracts import ToolCall
from mini_agent.cron.service import Reminder, ReminderService, ReminderStore, _next_occurrence
from mini_agent.integrations.calendar import PersonalCalendar
from mini_agent.integrations.external_calendar import ExternalCalendar
from mini_agent.integrations.github import GitHub
from mini_agent.integrations.search import WebSearch

SAMARA = ZoneInfo("Europe/Samara")
ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Mini-Agent//Calendar test//RU
X-WR-CALNAME:Расписание
BEGIN:VEVENT
UID:class@example.test
DTSTART;TZID=Europe/Samara:20261202T090000
DTEND;TZID=Europe/Samara:20261202T103000
RRULE:FREQ=WEEKLY;COUNT=3
SUMMARY:Лекция по Python
LOCATION:Аудитория 4
END:VEVENT
BEGIN:VEVENT
UID:cancelled@example.test
DTSTART;VALUE=DATE:20261210
DTEND;VALUE=DATE:20261211
STATUS:CANCELLED
SUMMARY:Отменено
END:VEVENT
END:VCALENDAR
"""


def json_response(data: dict) -> io.BytesIO:
    return io.BytesIO(json.dumps(data).encode())


def test_web_search_returns_sources_and_uses_configured_provider():
    opener = Mock()
    opener.open.side_effect = [
        json_response({"pages": [{"title": "Python", "key": "Python", "excerpt": "<b>Язык</b>"}]}),
        json_response(
            {
                "web": {
                    "results": [
                        {
                            "title": "Python Docs",
                            "url": "https://docs.python.org",
                            "description": "Docs",
                        },
                    ]
                }
            }
        ),
    ]
    with patch("mini_agent.http.build_opener", return_value=opener):
        wiki = WebSearch().search("язык Python", 2)
        brave = WebSearch("test-search-token").search("Python docs", 2)

    assert wiki["results"] == [
        {"title": "Python", "url": "https://ru.wikipedia.org/wiki/Python", "snippet": "Язык"},
    ]
    assert brave["results"][0]["url"] == "https://docs.python.org"
    wiki_request, brave_request = [call.args[0] for call in opener.open.call_args_list]
    assert parse_qs(urlsplit(wiki_request.full_url).query)["q"] == ["язык Python"]
    assert brave_request.get_header("X-subscription-token") == "test-search-token"


def test_personal_calendar_refreshes_token_and_limits_date_range():
    start = {"dateTime": "2026-12-10T09:00:00+04:00"}
    end = {"dateTime": "2026-12-10T10:00:00+04:00"}
    opener = Mock()
    opener.open.side_effect = [
        json_response({"access_token": "temporary-token", "expires_in": 3600}),
        json_response({"items": [{"summary": "Учёба", "start": start, "end": end}]}),
        json_response({"items": []}),
    ]
    settings = CalendarSettings(
        calendar_id="calendar@test.invalid",
        client_id="test-id",
        client_secret="test-secret",
        refresh_token="test-refresh",
    )
    client = PersonalCalendar(settings, SAMARA)
    with patch("mini_agent.http.build_opener", return_value=opener):
        assert client.events("2026-12-10")["events"][0]["title"] == "Учёба"
        assert client.events("2026-12-11")["events"] == []

    auth, first, second = [call.args[0] for call in opener.open.call_args_list]
    assert auth.full_url == "https://oauth2.googleapis.com/token"
    assert parse_qs(auth.data.decode())["refresh_token"] == ["test-refresh"]
    assert first.get_method() == "GET"
    assert first.get_header("Authorization") == "Bearer temporary-token"
    assert second.get_header("Authorization") == first.get_header("Authorization")
    assert urlsplit(first.full_url).path.endswith("/calendar%40test.invalid/events")
    params = parse_qs(urlsplit(first.full_url).query)
    assert params["timeMin"] == ["2026-12-10T00:00:00+04:00"]
    assert params["timeMax"] == ["2026-12-11T00:00:00+04:00"]


def test_external_ics_expands_weekly_events_and_ignores_cancelled_ones():
    opener = Mock()
    opener.open.return_value = io.BytesIO(ICS.encode())
    url = "https://university.example/schedule.ics"
    with patch("mini_agent.http.build_opener", return_value=opener):
        data = ExternalCalendar(url, SAMARA).events("2026-12-08", 10)

    assert data["source"] == url
    assert [row["start"] for row in data["events"]] == [
        "2026-12-09T09:00:00+04:00",
        "2026-12-16T09:00:00+04:00",
    ]
    assert all(row["title"] == "Лекция по Python" for row in data["events"])
    assert opener.open.call_args.args[0].get_method() == "GET"


def test_github_reads_public_repository_and_filters_out_pull_requests():
    opener = Mock()
    issue = {"number": 7, "title": "Улучшить поиск", "html_url": "https://github.com/x/y/issues/7"}
    opener.open.side_effect = [
        json_response({"full_name": "x/y", "html_url": "https://github.com/x/y"}),
        json_response({"items": [issue]}),
    ]
    client = GitHub()
    with patch("mini_agent.http.build_opener", return_value=opener):
        assert client.repository("https://github.com/x/y")["name"] == "x/y"
        assert client.issues("x/y")["issues"][0]["url"] == issue["html_url"]
        with pytest.raises(ValueError):
            client.issues("https://other.example/x/y")

    repo, search = [call.args[0] for call in opener.open.call_args_list]
    assert repo.full_url == "https://api.github.com/repos/x/y"
    assert parse_qs(urlsplit(search.full_url).query)["q"] == ["repo:x/y is:issue is:open"]


def test_reminder_survives_restart_and_retries_failed_delivery(tmp_path: Path):
    now = datetime.now(UTC)
    schedule = now + timedelta(minutes=1)
    database = tmp_path / "reminders.sqlite3"
    store = ReminderStore(database, SAMARA)
    item = store.schedule("Отправить отчёт", schedule.isoformat(), repeat="daily")
    restarted = ReminderStore(database, SAMARA)
    sender = AsyncMock(side_effect=[OSError("Telegram недоступен"), None])

    async def exercise():
        service = ReminderService(restarted)
        assert not await service.deliver_due(sender, now)
        with pytest.raises(OSError):
            await service.deliver_due(sender, schedule)
        assert restarted.list_active()["reminders"][0]["id"] == item["id"]
        assert await service.deliver_due(sender, schedule + timedelta(days=2))
        assert not await service.deliver_due(sender, schedule + timedelta(days=2))

    asyncio.run(exercise())
    sender.assert_awaited_with("Напоминание: Отправить отчёт")
    assert sender.await_count == 2
    saved = restarted.list_active()["reminders"][0]
    assert datetime.fromisoformat(saved["at"]).timestamp() == pytest.approx(
        (schedule + timedelta(days=3)).timestamp(), abs=1
    )
    restarted.cancel(item["id"])
    assert restarted.list_active()["reminders"] == []


def test_reminder_keeps_wall_time_after_dst_gap():
    zone = ZoneInfo("America/New_York")
    before_gap = datetime(2026, 3, 7, 2, 30, tzinfo=zone)
    reminder = Reminder(
        "test", "Напоминание", before_gap.timestamp(), "daily", zone.key, "02:30:00"
    )
    gap = _next_occurrence(reminder, before_gap)
    delivered = datetime.fromtimestamp(gap.timestamp(), zone)
    assert (delivered.day, delivered.hour, delivered.minute) == (8, 3, 30)
    reminder = Reminder("test", "Напоминание", gap.timestamp(), "daily", zone.key, "02:30:00")
    subsequent = _next_occurrence(reminder, delivered)
    assert (subsequent.day, subsequent.hour, subsequent.minute) == (9, 2, 30)


def test_cli_can_schedule_reminder_without_model(tmp_path: Path, capsys):
    config = tmp_path / "test.toml"
    database = tmp_path / "test.sqlite3"
    config.write_text(f"database = {json.dumps(str(database))}\n", encoding="utf-8")
    at = datetime.now(UTC) + timedelta(minutes=1)
    assert main(["--config", str(config), "remind", "Учёба", "--at", at.isoformat()]) == 0
    assert "назначено на" in capsys.readouterr().out
    assert ReminderStore(database, ZoneInfo("UTC")).list_active()["reminders"][0]["text"] == "Учёба"


def test_app_registers_functionality_as_native_tools(tmp_path: Path):
    settings = Settings(
        workspace=tmp_path,
        database=str(tmp_path / "data.sqlite3"),
        integrations=IntegrationSettings(timezone="Europe/Samara"),
    )

    async def check():
        async with build_app(settings) as app:
            names = {tool.name for tool in app.tools.specs()}
            assert {
                "web_search",
                "reminder_schedule",
                "personal_calendar_events",
                "external_calendar_events",
                "github_issues",
            } <= names
            result = await app.tools.execute(ToolCall("test", "local_time", {}))
            assert json.loads(result)["timezone"] == "Europe/Samara"

    asyncio.run(check())

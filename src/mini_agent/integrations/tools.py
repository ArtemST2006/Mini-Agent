"""Регистрация инструментов пяти базовых функций ассистента."""

from datetime import datetime

from mini_agent.agent.tools.registry import ToolRegistry, native_tool
from mini_agent.config.schema import IntegrationSettings
from mini_agent.cron.service import ReminderStore
from mini_agent.integrations.calendar import PersonalCalendar
from mini_agent.integrations.external_calendar import ExternalCalendar
from mini_agent.integrations.github import GitHub
from mini_agent.integrations.search import WebSearch


def register_assistant_tools(
    registry: ToolRegistry, settings: IntegrationSettings, reminders: ReminderStore
) -> None:
    zone = reminders.zone
    search = WebSearch(settings.brave_key)
    personal = PersonalCalendar(settings.calendar, zone)
    external = ExternalCalendar(settings.external_calendar_url, zone)
    github = GitHub(settings.github_token)

    def local_time() -> dict:
        return {"time": datetime.now(zone).isoformat(timespec="seconds"), "timezone": zone.key}

    tools = (
        native_tool(
            "web_search",
            "Найти информацию в интернете. Вернуть заголовки, ссылки и отрывки источников.",
            search.search,
            required=("query",),
            integers=("limit",),
        ),
        native_tool(
            "local_time",
            "Узнать текущую дату, время и часовой пояс владельца для относительных сроков.",
            local_time,
            required=(),
        ),
        native_tool(
            "reminder_schedule",
            "Запланировать напоминание. at в ISO 8601, repeat — once, daily или weekly. "
            "Для «через час» или «завтра» сначала вызови local_time.",
            reminders.schedule,
            required=("text", "at"),
            optional=("repeat",),
        ),
        native_tool(
            "reminder_list",
            "Показать активные напоминания и их ID.",
            reminders.list_active,
            required=(),
            integers=("limit",),
        ),
        native_tool(
            "reminder_cancel",
            "Отменить напоминание по ID из reminder_list.",
            reminders.cancel,
            required=("reminder_id",),
        ),
        native_tool(
            "personal_calendar_events",
            "Прочитать события личного Google Calendar. date в формате YYYY-MM-DD. "
            "Без date используется сегодня, без days — один день.",
            personal.events,
            required=(),
            optional=("date",),
            integers=("days",),
        ),
        native_tool(
            "external_calendar_events",
            "Прочитать внешнее расписание из настроенного ICS. date в формате YYYY-MM-DD. "
            "Без date используется сегодня, без days — 30 дней.",
            external.events,
            required=(),
            optional=("date",),
            integers=("days",),
        ),
        native_tool(
            "github_repository",
            "Показать описание, основную ветку и ссылку на GitHub-репозиторий owner/repo.",
            github.repository,
            required=("repository",),
        ),
        native_tool(
            "github_issues",
            "Показать открытые задачи репозитория GitHub owner/repo и ссылки на них.",
            github.issues,
            required=("repository",),
            integers=("limit",),
        ),
    )
    for tool in tools:
        registry.register(tool)

"""Постоянные напоминания и доставка владельцу."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from filelock import FileLock, Timeout

from mini_agent.dates import parse_timestamp
from mini_agent.observability.tracing import span
from mini_agent.session.database import connect

logger = logging.getLogger(__name__)
REPEAT_DAYS = {"daily": 1, "weekly": 7}


@dataclass(frozen=True)
class Reminder:
    id: str
    text: str
    due_at: float
    repeat: str
    timezone: str
    wall_time: str

    def as_result(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "at": datetime.fromtimestamp(self.due_at, ZoneInfo(self.timezone)).isoformat(
                timespec="seconds"
            ),
            "repeat": self.repeat,
        }


class ReminderStore:
    def __init__(self, database: str | Path, zone: ZoneInfo) -> None:
        self.database = Path(database).resolve()
        self.zone = zone
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.database) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY,
                    text TEXT NOT NULL,
                    due_at REAL NOT NULL,
                    repeat TEXT NOT NULL CHECK (repeat IN ('once', 'daily', 'weekly')),
                    timezone TEXT NOT NULL,
                    wall_time TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'delivered', 'cancelled'))
                );
                CREATE INDEX IF NOT EXISTS reminders_due_at ON reminders(due_at, id)
                    WHERE status = 'active';
            """)

    def schedule(self, text: str, at: str, repeat: str = "once") -> dict:
        text = text.strip()
        if not 1 <= len(text) <= 1500:
            raise ValueError("Текст напоминания должен содержать от 1 до 1500 символов")
        if repeat not in {"once", *REPEAT_DAYS}:
            raise ValueError("Повтор должен быть once, daily или weekly")
        local_at = parse_timestamp(at, self.zone).astimezone(self.zone)
        due_at = local_at.timestamp()
        if due_at <= datetime.now(UTC).timestamp():
            raise ValueError("Укажите будущее время напоминания")
        reminder = Reminder(
            uuid4().hex, text, due_at, repeat, self.zone.key, local_at.time().isoformat()
        )
        with connect(self.database) as connection:
            connection.execute(
                """
                INSERT INTO reminders (id, text, due_at, repeat, timezone, wall_time)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    reminder.id,
                    reminder.text,
                    reminder.due_at,
                    reminder.repeat,
                    reminder.timezone,
                    reminder.wall_time,
                ),
            )
        return reminder.as_result()

    def list_active(self, limit: int = 10) -> dict:
        if not 1 <= limit <= 20:
            raise ValueError("Можно показать от 1 до 20 напоминаний")
        with connect(self.database) as connection:
            rows = connection.execute(
                """
                SELECT id, text, due_at, repeat, timezone, wall_time FROM reminders
                WHERE status = 'active' ORDER BY due_at, id LIMIT ?
                """,
                (limit,),
            )
            return {"reminders": [Reminder(*row).as_result() for row in rows]}

    def cancel(self, reminder_id: str) -> dict:
        with connect(self.database) as connection:
            updated = connection.execute(
                "UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status = 'active'",
                (reminder_id,),
            ).rowcount
        if not updated:
            raise ValueError("Активное напоминание с таким ID не найдено")
        return {"cancelled": reminder_id}

    def due(self, now: datetime) -> Reminder | None:
        with connect(self.database) as connection:
            row = connection.execute(
                """
                SELECT id, text, due_at, repeat, timezone, wall_time FROM reminders
                WHERE status = 'active' AND due_at <= ? ORDER BY due_at, id LIMIT 1
                """,
                (now.timestamp(),),
            ).fetchone()
        return Reminder(*row) if row else None

    def mark_delivered(self, reminder: Reminder, now: datetime) -> None:
        with connect(self.database) as connection:
            if reminder.repeat == "once":
                connection.execute(
                    "UPDATE reminders SET status = 'delivered' WHERE id = ? AND status = 'active'",
                    (reminder.id,),
                )
            else:
                next_time = _next_occurrence(reminder, now)
                connection.execute(
                    "UPDATE reminders SET due_at = ? WHERE id = ? AND status = 'active'",
                    (next_time.timestamp(), reminder.id),
                )


class ReminderService:
    def __init__(self, store: ReminderStore) -> None:
        self.store = store
        self.lock = FileLock(f"{store.database}.reminders.lock", timeout=0)

    async def run(self, send: Callable[[str], Awaitable[None]]) -> None:
        try:
            self.lock.acquire()
        except Timeout:
            raise RuntimeError("Для этой базы уже запущена доставка напоминаний") from None
        try:
            while True:
                try:
                    delivered = await self.deliver_due(send, datetime.now(UTC))
                except (OSError, RuntimeError) as error:
                    logger.warning(
                        "reminder.delivery_failed", extra={"error_type": type(error).__name__}
                    )
                    await asyncio.sleep(5)
                else:
                    if not delivered:
                        await asyncio.sleep(1)
        finally:
            self.lock.release()

    async def deliver_due(self, send: Callable[[str], Awaitable[None]], now: datetime) -> bool:
        reminder = await asyncio.to_thread(self.store.due, now)
        if reminder is None:
            return False
        with span("reminder.deliver", {"reminder.id": reminder.id}):
            await send(f"Напоминание: {reminder.text}")
            await asyncio.to_thread(self.store.mark_delivered, reminder, now)
        return True


def _next_occurrence(reminder: Reminder, now: datetime) -> datetime:
    zone = ZoneInfo(reminder.timezone)
    previous = datetime.fromtimestamp(reminder.due_at, zone)
    local_now = now.astimezone(zone)
    days = REPEAT_DAYS[reminder.repeat]
    cycles = (local_now.date() - previous.date()).days // days
    wall_time = time.fromisoformat(reminder.wall_time)
    day = previous.date() + timedelta(days=cycles * days)
    candidate = datetime.combine(day, wall_time, tzinfo=zone)
    if candidate.timestamp() <= now.timestamp():
        return datetime.combine(day + timedelta(days=days), wall_time, tzinfo=zone)
    return candidate

"""Асинхронный Telegram-канал для одного владельца."""

import asyncio
import logging
from pathlib import Path

from filelock import FileLock, Timeout

from mini_agent import PROJECT_NAME
from mini_agent.bus.queue import PersistentTaskQueue
from mini_agent.cron.service import ReminderService
from mini_agent.http import HTTPRequestError, http_open, read_json

logger = logging.getLogger(__name__)
LONG_POLL = 25
MAX_CHUNK = 1_900


class TelegramChannel:
    title = PROJECT_NAME

    def __init__(
        self,
        queue: PersistentTaskQueue,
        *,
        token: str,
        owner_id: int,
        session_id: str,
        reminders: ReminderService | None = None,
    ) -> None:
        self.queue = queue
        self.token = token
        self.owner_id = owner_id
        self.session_id = session_id
        self.reminders = reminders
        self.bot_id = token.partition(":")[0]
        self.delivery_key = f"{self.bot_id}:{owner_id}"
        self.lock = FileLock(Path(f"{queue.database}.telegram-{self.bot_id}.lock"), timeout=0)

    async def start(self) -> None:
        try:
            self.lock.acquire()
        except Timeout:
            raise RuntimeError("Telegram-канал уже запущен для этого бота и базы") from None
        tasks = []
        try:
            await self._api("setMyName", {"name": self.title})
            await self._api(
                "setMyCommands",
                {
                    "commands": [
                        {"command": "start", "description": f"Открыть чат «{self.title}»"},
                        {"command": "remember", "description": "Сохранить запись в памяти"},
                        {"command": "recall", "description": "Найти запись в памяти"},
                    ]
                },
            )
            tasks = [asyncio.create_task(self._poll()), asyncio.create_task(self._deliver())]
            if self.reminders is not None:
                tasks.append(asyncio.create_task(self.reminders.run(self._send_reminder)))
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.lock.release()

    async def _poll(self) -> None:
        offset = 0
        while True:
            try:
                updates = await self._api(
                    "getUpdates",
                    {
                        "offset": offset,
                        "timeout": LONG_POLL,
                        "allowed_updates": ["message"],
                    },
                )
                for update in updates:
                    update_id = update["update_id"]
                    await self._accept(update)
                    offset = update_id + 1
            except HTTPRequestError as error:
                await self._retry(error)

    async def _accept(self, update: dict) -> None:
        message = update.get("message", {})
        sender, chat = message.get("from", {}), message.get("chat", {})
        if (
            sender.get("id") != self.owner_id
            or chat.get("type") != "private"
            or chat.get("id") != self.owner_id
        ):
            return
        text = message.get("text", "").strip()
        if not text:
            return
        command = text.split(maxsplit=1)[0]
        if command in {"/start", "/help"}:
            await self.send(
                self.session_id,
                f"{self.title}\nОтправь сообщение, чтобы продолжить диалог.\n"
                "/remember текст — сохранить факт\n/recall запрос — найти запись",
            )
            return
        await self.queue.enqueue(
            self.session_id,
            "telegram",
            text,
            task_id=f"telegram:{self.delivery_key}:{update['update_id']}",
            delivery_key=self.delivery_key,
        )

    async def _deliver(self) -> None:
        while True:
            result = await self.queue.next_delivery(self.delivery_key)
            if result is None:
                await asyncio.sleep(0.3)
                continue
            try:
                prefix = "Ошибка. " if result.state == "failed" else ""
                await self.send(self.session_id, prefix + (result.text or "Нет ответа"))
            except HTTPRequestError as error:
                await self._retry(error)
            else:
                await self.queue.mark_delivered(result.task_id, self.delivery_key)

    async def _send_reminder(self, text: str) -> None:
        await self.send(self.session_id, text)

    async def send(self, session_id: str, text: str) -> None:
        if session_id != self.session_id:
            raise ValueError("Эта сессия не привязана к владельцу бота")
        for start in range(0, len(text), MAX_CHUNK):
            await self._api(
                "sendMessage",
                {
                    "chat_id": self.owner_id,
                    "text": text[start : start + MAX_CHUNK],
                },
            )

    async def _api(self, method: str, payload: dict):
        return await asyncio.to_thread(self._call, method, payload)

    def _call(self, method: str, payload: dict):
        try:
            with http_open(
                f"https://api.telegram.org/bot{self.token}/{method}",
                timeout=LONG_POLL + 10 if method == "getUpdates" else 10,
                payload=payload,
            ) as response:
                data = read_json(response)
        except HTTPRequestError as error:
            raise HTTPRequestError(f"Telegram {method}: {error}", error.status) from None
        if not isinstance(data, dict) or data.get("ok") is not True:
            status = data.get("error_code") if isinstance(data, dict) else None
            raise HTTPRequestError(f"Telegram {method}: запрос не выполнен", status)
        return data.get("result")

    @staticmethod
    async def _retry(error: HTTPRequestError) -> None:
        if error.status in {400, 401, 403, 404, 409}:
            raise error
        logger.warning("telegram.retry", extra={"status": error.status})
        await asyncio.sleep(5 if error.status == 429 else 2)

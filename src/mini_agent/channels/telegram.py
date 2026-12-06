"""Заготовка асинхронного Telegram-канала."""

from mini_agent import PROJECT_NAME
from mini_agent.contracts import TaskQueue


class TelegramChannel:
    title = PROJECT_NAME

    def __init__(self, queue: TaskQueue, *, token: str, owner_id: int, session_id: str) -> None:
        self.queue = queue
        self.token = token
        self.owner_id = owner_id
        self.session_id = session_id

    async def start(self) -> None:
        """TODO: показать название, проверять владельца и принимать задачи в общую очередь."""
        raise NotImplementedError("Приём сообщений в Telegram пока не реализован")

    async def send(self, session_id: str, text: str) -> None:
        """TODO: доставить ответ или напоминание владельцу по привязке сессии."""
        raise NotImplementedError("Доставка сообщений в Telegram пока не реализована")

from collections.abc import Sequence

from mini_agent.contracts import Message


class ConversationRepository:
    async def load(self, session_id: str) -> Sequence[Message]:
        """TODO: восстановление краткосрочного контекста и сохранённой сводки."""
        raise NotImplementedError("Хранилище диалога пока не реализовано")

    async def append(self, session_id: str, message: Message) -> None:
        raise NotImplementedError("Сохранение сообщения пока не реализовано")

    async def save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        raise NotImplementedError("Сохранение контекста в постоянной памяти пока не реализовано")


class InMemoryConversationStore:
    """Контекст локального CLI на время жизни процесса."""

    def __init__(self) -> None:
        self._sessions: dict[str, tuple[Message, ...]] = {}

    async def load(self, session_id: str) -> Sequence[Message]:
        return self._sessions.get(session_id, ())

    async def append(self, session_id: str, message: Message) -> None:
        history = self._sessions.get(session_id, ())
        self._sessions[session_id] = (*history, message)

    async def save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        self._sessions[session_id] = tuple(messages)

"""Общие контракты команды. Изменения сначала согласовываем в PR.

Транспорт LLM, формат хранения и UI не должны проникать в модели ядра.
Это стартовые интерфейсы, которые можно пересмотреть до реализации.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True)
class ModelReply:
    message: Message
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Task:
    id: str
    session_id: str
    channel: str
    text: str


@dataclass(frozen=True)
class TaskResult:
    task_id: str
    state: Literal["queued", "running", "done", "failed"]
    text: str | None = None


@dataclass(frozen=True)
class MemoryHit:
    id: str
    text: str
    score: float


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str


class LLMGateway(Protocol):
    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelReply: ...

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


class ConversationStore(Protocol):
    async def load(self, session_id: str) -> Sequence[Message]: ...

    async def append(self, session_id: str, message: Message) -> None: ...

    async def save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        """Atomically save the working context, including compaction and complete tool pairs."""
        ...


class LongTermMemory(Protocol):
    async def remember(self, text: str) -> str: ...

    async def search(self, query: str, limit: int = 5) -> Sequence[MemoryHit]: ...


class TaskQueue(Protocol):
    async def enqueue(self, session_id: str, channel: str, text: str) -> Task:
        """Сохранить задачу в состоянии queued и вернуть её идентификатор."""
        ...

    async def claim(self) -> Task | None:
        """Атомарно взять первую доступную задачу по порядку внутри её сессии."""
        ...

    async def finish(self, result: TaskResult) -> None:
        """Зафиксировать итог выполнения задачи, взятой через claim."""
        ...

    async def get_result(self, task_id: str) -> TaskResult | None: ...


class Tool(Protocol):
    spec: ToolSpec

    async def execute(self, arguments: dict[str, object]) -> str: ...


class Sandbox(Protocol):
    async def run(
        self, command: str, shell: Literal["bash", "pwsh"] = "bash"
    ) -> CommandResult: ...


class Channel(Protocol):
    async def start(self) -> None: ...

    async def send(self, session_id: str, text: str) -> None: ...

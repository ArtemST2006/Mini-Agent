import asyncio
from collections.abc import Callable

from mini_agent import PROJECT_NAME
from mini_agent.agent.context import ContextManager, clip_text
from mini_agent.agent.tools.registry import ToolRegistry
from mini_agent.contracts import ConversationStore, LLMGateway, Message, Task


class Agent:
    def __init__(
        self,
        gateway: LLMGateway,
        conversations: ConversationStore,
        context: ContextManager,
        tools: ToolRegistry,
        *,
        system_prompt: Callable[[], str] | None = None,
        max_steps: int = 12,
    ) -> None:
        if max_steps < 1:
            raise ValueError("Циклу нужен хотя бы один шаг с инструментами")
        self.gateway = gateway
        self.conversations = conversations
        self.context = context
        self.tools = tools
        self.system_prompt = system_prompt
        self.max_steps = max_steps
        self._sessions: dict[str, asyncio.Lock] = {}

    async def run(self, task: Task) -> str:
        if not task.text.strip():
            raise ValueError("Введите сообщение")
        lock = self._sessions.setdefault(task.session_id, asyncio.Lock())
        async with lock:
            return await self._run_turn(task)

    async def _run_turn(self, task: Task) -> str:
        system = Message(
            "system",
            self.system_prompt() if self.system_prompt else f"Ты ассистент {PROJECT_NAME}.",
        )
        messages = [*await self.conversations.load(task.session_id), Message("user", task.text)]
        tools = self.tools.specs()
        seen: set[str] = set()

        for step in range(self.max_steps + 1):
            available = tools if step < self.max_steps else []
            prepared = await self.context.prepare(
                task.session_id, messages, system=system, tools=available
            )
            reply = await self.gateway.complete([system, *prepared], available)
            answer = reply.message
            if answer.role != "assistant":
                raise RuntimeError("Шлюз вернул сообщение с неверной ролью")
            if not answer.tool_calls:
                if not answer.content:
                    raise RuntimeError("Шлюз вернул пустой ответ")
                await self.conversations.save_context(task.session_id, [*prepared, answer])
                return answer.content
            if not available:
                raise RuntimeError("Достигнут предел вызовов инструментов")

            ids = {call.id for call in answer.tool_calls}
            if "" in ids or len(ids) != len(answer.tool_calls) or ids & seen:
                raise RuntimeError("Шлюз вернул повторяющиеся или пустые идентификаторы вызовов")
            seen.update(ids)
            messages = [*prepared, answer]
            for call in answer.tool_calls:
                output = clip_text(await self.tools.execute(call), 12_000)
                messages.append(Message("tool", output, tool_call_id=call.id))
            await self.conversations.save_context(task.session_id, messages)

        raise RuntimeError("Достигнут предел вызовов инструментов")

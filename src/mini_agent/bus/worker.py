import asyncio
import logging
from pathlib import Path

from filelock import FileLock, Timeout
from opentelemetry.trace import StatusCode

from mini_agent.agent.loop import Agent
from mini_agent.bus.queue import PersistentTaskQueue
from mini_agent.contracts import LongTermMemory, Task, TaskResult
from mini_agent.observability.tracing import TaskTracer

logger = logging.getLogger(__name__)
POLL_INTERVAL = 0.15


class TaskWorker:
    def __init__(
        self, queue: PersistentTaskQueue, agent: Agent, memory: LongTermMemory | None = None
    ) -> None:
        self.queue = queue
        self.agent = agent
        self.memory = memory
        self.lock = FileLock(Path(f"{queue.database}.worker.lock"), timeout=0)
        self._running = asyncio.Lock()
        self.tracer = TaskTracer()

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            if await self.run_once():
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_INTERVAL)
            except TimeoutError:
                pass

    async def run_once(self) -> bool:
        if self._running.locked():
            return False
        async with self._running:
            return await self._claim_and_execute()

    async def _claim_and_execute(self) -> bool:
        # Блокировка файла координирует worker в разных процессах.
        try:
            self.lock.acquire()
        except Timeout:
            return False
        try:
            recovered = await self.queue.recover_interrupted()
            if recovered:
                logger.warning("task.interrupted", extra={"count": recovered})
            task = await self.queue.claim()
            if task is None:
                return False
            await self._execute(task)
            return True
        finally:
            self.lock.release()

    async def _execute(self, task: Task) -> None:
        with self.tracer.span("task.run", task) as current:
            try:
                answer = await self._answer(task)
            except asyncio.CancelledError:
                await asyncio.shield(
                    self.queue.finish(
                        TaskResult(
                            task.id,
                            "failed",
                            "Выполнение остановлено. Проверьте результат инструментов.",
                        )
                    )
                )
                raise
            except Exception as error:
                message = (
                    str(error)
                    if isinstance(error, (ValueError, RuntimeError))
                    else "Внутренняя ошибка при выполнении задачи"
                )
                current.set_attribute("error.type", type(error).__name__)
                result = TaskResult(task.id, "failed", message)
            else:
                result = TaskResult(task.id, "done", answer)
            current.set_attribute("task.state", result.state)
            if result.state == "failed":
                current.set_status(StatusCode.ERROR)
            await self.queue.finish(result)

    async def _answer(self, task: Task) -> str:
        command, *args = task.text.split(maxsplit=1)
        if command in {"/remember", "/recall"}:
            if not args:
                raise ValueError(f"Используйте {command} с текстом")
            if self.memory is None:
                raise ValueError("Настройте модель embeddings в LLM-шлюзе")
            if command == "/remember":
                with self.tracer.span("memory.remember", task):
                    await self.memory.remember(args[0])
                return "Запомнила."
            with self.tracer.span("memory.search", task):
                hits = await self.memory.search(args[0])
            return "\n".join(f"• {hit.text}" for hit in hits) or "Подходящих записей нет."
        return await self.agent.run(task)

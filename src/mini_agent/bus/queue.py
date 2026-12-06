from mini_agent.contracts import Task, TaskResult


class PersistentTaskQueue:
    """Заготовка очереди для одного хранилища и нескольких каналов."""

    async def enqueue(self, session_id: str, channel: str, text: str) -> Task:
        raise NotImplementedError("Общая очередь пока не реализована")

    async def claim(self) -> Task | None:
        """TODO: перевести queued в running, учитывая активную задачу той же сессии."""
        raise NotImplementedError("Получение задачи пока не реализовано")

    async def finish(self, result: TaskResult) -> None:
        raise NotImplementedError("Завершение задачи пока не реализовано")

    async def get_result(self, task_id: str) -> TaskResult | None:
        raise NotImplementedError("Чтение результата пока не реализовано")

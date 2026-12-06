"""Граница интеграции с OpenTelemetry."""

from contextlib import AbstractContextManager

from mini_agent.contracts import Task


class TaskTracer:
    def span(self, name: str, task: Task) -> AbstractContextManager[None]:
        """TODO: открыть span задачи или дочерний span текущей трассы."""
        raise NotImplementedError("Трассировка пока не подключена")

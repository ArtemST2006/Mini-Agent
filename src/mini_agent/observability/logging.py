"""JSON-журнал приложения с контекстом задачи и трассы."""

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from opentelemetry.trace import get_current_span

from mini_agent.contracts import Task

current_task: ContextVar[Task | None] = ContextVar("current_task", default=None)


def correlation_fields() -> dict[str, str]:
    fields = {}
    if task := current_task.get():
        fields.update(task_id=task.id, session_id=task.session_id, channel=task.channel)
    span_context = get_current_span().get_span_context()
    if span_context.is_valid:
        fields.update(
            trace_id=f"{span_context.trace_id:032x}", span_id=f"{span_context.span_id:016x}"
        )
    return fields


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
            **correlation_fields(),
        }
        for key in (
            "operation",
            "status",
            "duration_ms",
            "error_type",
            "model",
            "call_id",
            "count",
        ):
            if key in record.__dict__:
                data[key] = record.__dict__[key]
        return json.dumps(data, ensure_ascii=False)


@contextmanager
def configure_logging() -> Iterator[None]:
    logger = logging.getLogger("mini_agent")
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    previous_level, previous_propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        logger.propagate = previous_propagate
        handler.close()

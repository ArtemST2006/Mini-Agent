"""Трассировка задач, моделей и инструментов через OpenTelemetry."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, StatusCode, Tracer

from mini_agent.contracts import Task
from mini_agent.observability.logging import current_task

logger = logging.getLogger(__name__)
_tracer: ContextVar[Tracer | None] = ContextVar("mini_agent_tracer", default=None)


@contextmanager
def configure_tracing(endpoint: str) -> Iterator[None]:
    provider = TracerProvider(resource=Resource.create({"service.name": "mini-agent"}))
    if endpoint:
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, timeout=5))
        )
    token = _tracer.set(provider.get_tracer("mini_agent"))
    try:
        yield
    finally:
        _tracer.reset(token)
        provider.shutdown()


@contextmanager
def span(name: str, attributes: dict[str, str] | None = None) -> Iterator[Span]:
    started = perf_counter()
    tracer = _tracer.get() or trace.get_tracer(__name__)
    with tracer.start_as_current_span(
        name, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as current:
        error_type = None
        try:
            yield current
        except BaseException as error:
            error_type = type(error).__name__
            current.set_attribute("error.type", error_type)
            current.set_status(StatusCode.ERROR)
            raise
        finally:
            status = getattr(current, "status", None)
            failed = error_type or (status and status.status_code == StatusCode.ERROR)
            logger.info(
                "operation.finished",
                extra={
                    "operation": name,
                    "status": "error" if failed else "ok",
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                    "error_type": error_type,
                },
            )


class TaskTracer:
    @contextmanager
    def span(self, name: str, task: Task) -> Iterator[Span]:
        token = current_task.set(task)
        try:
            with span(
                name,
                {
                    "task.id": task.id,
                    "session.id": task.session_id,
                    "task.channel": task.channel,
                },
            ) as current:
                yield current
        finally:
            current_task.reset(token)

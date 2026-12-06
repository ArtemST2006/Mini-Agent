"""Локальный журнал токенов и стоимости, возвращённых шлюзом."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from mini_agent.observability.logging import correlation_fields
from mini_agent.session.database import connect


@dataclass(frozen=True)
class GatewayUsage:
    call_id: str | None
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None


class UsageStore:
    def __init__(self, database: str | Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.database) as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS gateway_usage (
                    position INTEGER PRIMARY KEY,
                    time TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL,
                    call_id TEXT,
                    model TEXT NOT NULL,
                    input_tokens INTEGER,
                    output_tokens INTEGER,
                    cost_usd TEXT,
                    task_id TEXT,
                    trace_id TEXT
                )
            """)

    def record(self, operation: str, status: str, usage: GatewayUsage) -> None:
        fields = correlation_fields()
        with connect(self.database) as connection:
            connection.execute(
                """
                INSERT INTO gateway_usage (
                    time, operation, status, call_id, model, input_tokens, output_tokens,
                    cost_usd, task_id, trace_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(UTC).isoformat(),
                    operation,
                    status,
                    usage.call_id,
                    usage.model,
                    usage.input_tokens,
                    usage.output_tokens,
                    str(usage.cost_usd) if usage.cost_usd is not None else None,
                    fields.get("task_id"),
                    fields.get("trace_id"),
                ),
            )

    def report(self, limit: int = 10) -> str:
        with connect(self.database) as connection:
            rows = connection.execute("""
                SELECT model, COUNT(*), SUM(input_tokens), SUM(output_tokens)
                FROM gateway_usage GROUP BY model ORDER BY model
            """).fetchall()
            costs = {}
            for model, cost in connection.execute(
                "SELECT model, cost_usd FROM gateway_usage WHERE cost_usd IS NOT NULL"
            ):
                amount, count = costs.get(model, (Decimal(0), 0))
                costs[model] = (amount + Decimal(cost), count + 1)
            recent = connection.execute(
                """
                SELECT operation, status, call_id, task_id, trace_id
                FROM gateway_usage ORDER BY position DESC LIMIT ?
            """,
                (limit,),
            ).fetchall()

        if not rows:
            return "Вызовов шлюза пока нет."
        lines = ["Известный расход", "Модель | Вызовы | Входные токены | Выходные токены | USD"]
        for model, calls, inputs, outputs in rows:
            amount, count = costs.get(model, (None, 0))
            cost = f"${amount:f} ({count}/{calls})" if amount is not None else "—"
            lines.append(f"{model} | {calls} | {_shown(inputs)} | {_shown(outputs)} | {cost}")
        lines.extend(["", "Операция | Статус | ID LiteLLM | ID задачи | ID трассы"])
        lines.extend(" | ".join(_shown(value) for value in row) for row in recent)
        return "\n".join(lines)


def _shown(value: object) -> str:
    return "—" if value is None else str(value)

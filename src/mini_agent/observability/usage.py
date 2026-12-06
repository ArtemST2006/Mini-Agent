"""Данные об одном запросе модели из LLM-шлюза."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class GatewayUsage:
    call_id: str | None
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None

import asyncio
import json
import logging
import sqlite3
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from mini_agent.contracts import Message, ModelReply, ToolCall, ToolSpec
from mini_agent.http import HTTPRequestError, http_open, read_json, validate_http_url
from mini_agent.observability.tracing import span
from mini_agent.observability.usage import GatewayUsage, UsageStore

logger = logging.getLogger(__name__)


class GatewayError(RuntimeError):
    pass


def serialize_message(message: Message) -> dict:
    data = {"role": message.role, "content": message.content}
    if message.tool_call_id is not None:
        data["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        data["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                },
            }
            for call in message.tool_calls
        ]
    return data


def serialize_tool(tool: ToolSpec) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


class ProxyGateway:
    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        key: str = "",
        embedding_model: str = "",
        timeout: float = 90,
        reply_tokens: int = 2048,
        usage: UsageStore | None = None,
    ) -> None:
        self.base_url = validate_http_url(base_url).rstrip("/")
        if urlsplit(self.base_url).query:
            raise ValueError("Базовый URL шлюза не должен содержать параметры запроса")
        self.model = model
        self.embedding_model = embedding_model
        self.timeout = timeout
        self.reply_tokens = reply_tokens
        self.usage = usage
        self.headers = {"Accept": "application/json"}
        if key:
            self.headers["Authorization"] = f"Bearer {key}"

    async def complete(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ModelReply:
        payload = {
            "model": self.model,
            "messages": [serialize_message(message) for message in messages],
            "max_tokens": self.reply_tokens,
        }
        if tools:
            payload["tools"] = [serialize_tool(tool) for tool in tools]
        data = await self._request("/chat/completions", payload)
        try:
            choice = data["choices"][0]
            if choice.get("finish_reason") == "length":
                raise GatewayError("Шлюз исчерпал лимит генерации до завершения ответа")
            raw = choice["message"]
            if raw["role"] != "assistant":
                raise ValueError("Ожидался ответ ассистента")
            calls = []
            for call in raw.get("tool_calls") or ():
                function = call["function"]
                args = json.loads(function["arguments"])
                if (
                    call["type"] != "function"
                    or not isinstance(args, dict)
                    or not isinstance(call["id"], str)
                    or not call["id"]
                    or not isinstance(function["name"], str)
                ):
                    raise ValueError("Некорректный вызов инструмента")
                calls.append(ToolCall(call["id"], function["name"], args))
            content = raw.get("content") or raw.get("refusal")
            if content is not None and not isinstance(content, str):
                raise ValueError("Ожидался текстовый ответ")
            usage = data.get("usage") or {}
            return ModelReply(
                Message("assistant", content, tuple(calls)),
                _tokens(usage.get("prompt_tokens")) or 0,
                _tokens(usage.get("completion_tokens")) or 0,
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise GatewayError("Шлюз вернул некорректный ответ chat/completions") from None

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if not texts:
            return []
        if not self.embedding_model:
            raise GatewayError("Модель для embeddings не настроена")
        data = await self._request(
            "/embeddings", {"model": self.embedding_model, "input": list(texts)}
        )
        try:
            rows = sorted(data["data"], key=lambda item: item["index"])
            if [item["index"] for item in rows] != list(range(len(texts))):
                raise ValueError("Некорректный набор embeddings")
            return [[float(value) for value in item["embedding"]] for item in rows]
        except (KeyError, TypeError, ValueError):
            raise GatewayError("Шлюз вернул некорректный ответ embeddings") from None

    async def models(self) -> set[str]:
        data, _, _ = await asyncio.to_thread(self._http, "/models")
        try:
            return {row["id"] for row in data["data"] if isinstance(row["id"], str)}
        except (KeyError, TypeError):
            raise GatewayError("LLM-шлюз вернул некорректный список моделей") from None

    async def _request(self, path: str, payload: dict) -> dict:
        operation = path.removeprefix("/")
        model = payload["model"]
        with span(
            "gateway.request", {"gen_ai.operation.name": operation, "gen_ai.request.model": model}
        ) as current:
            try:
                data, call_id, cost = await asyncio.to_thread(self._http, path, payload)
            except GatewayError:
                await self._record(operation, "error", GatewayUsage(None, model))
                raise
            raw = data.get("usage")
            raw = raw if isinstance(raw, dict) else {}
            usage = GatewayUsage(
                call_id,
                model,
                _tokens(raw.get("prompt_tokens")),
                _tokens(raw.get("completion_tokens")),
                cost,
            )
            for key, value in {
                "litellm.call_id": call_id,
                "gen_ai.usage.input_tokens": usage.input_tokens,
                "gen_ai.usage.output_tokens": usage.output_tokens,
                "litellm.cost_usd": float(cost) if cost is not None else None,
            }.items():
                if value is not None:
                    current.set_attribute(key, value)
            await self._record(operation, "ok", usage)
            return data

    async def _record(self, operation: str, status: str, usage: GatewayUsage) -> None:
        logger.info(
            "gateway.usage",
            extra={
                "operation": operation,
                "status": status,
                "model": usage.model,
                "call_id": usage.call_id,
            },
        )
        if self.usage is not None:
            try:
                await asyncio.to_thread(self.usage.record, operation, status, usage)
            except sqlite3.Error:
                logger.warning("gateway.usage_store_error")

    def _http(
        self, path: str, payload: dict | None = None
    ) -> tuple[dict, str | None, Decimal | None]:
        try:
            with http_open(
                self.base_url + path,
                timeout=self.timeout,
                payload=payload,
                headers=self.headers,
                method="GET" if payload is None else "POST",
            ) as response:
                data = read_json(response)
                call_id = response.headers.get("x-litellm-call-id")
                cost = _cost(response.headers.get("x-litellm-response-cost"))
        except HTTPRequestError as error:
            if _budget_exhausted(error.response_body):
                raise GatewayError(
                    f"LLM-шлюз: исчерпан бюджет виртуального ключа. {error}"
                ) from None
            hint = ""
            if error.status is None:
                hint = f". Проверьте запуск LiteLLM Proxy и его адрес {self.base_url}"
            elif error.status == 401:
                hint = ". Проверьте виртуальный ключ шлюза"
            elif error.status == 403:
                hint = ". Проверьте доступ ключа к модели"
            elif error.status == 429:
                hint = ". Проверьте бюджет ключа и лимиты провайдера"
            raise GatewayError(f"LLM-шлюз: {error}{hint}") from error
        if not isinstance(data, dict):
            raise GatewayError("LLM-шлюз вернул ответ неожиданного формата")
        return data, call_id, cost


def _tokens(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _cost(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _budget_exhausted(body: bytes) -> bool:
    try:
        error = json.loads(body)["error"]
        description = f"{error.get('type', '')} {error.get('message', '')}".casefold()
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return "budget" in description and ("exceed" in description or "exhaust" in description)

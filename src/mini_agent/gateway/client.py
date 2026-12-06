import asyncio
import json
from collections.abc import Sequence
from urllib.parse import urlsplit

from mini_agent.contracts import Message, ModelReply, ToolCall, ToolSpec
from mini_agent.http import HTTPRequestError, http_open, read_json, validate_http_url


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
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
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
    ) -> None:
        self.base_url = validate_http_url(base_url).rstrip("/")
        if urlsplit(self.base_url).query:
            raise ValueError("Базовый URL шлюза не должен содержать параметры запроса")
        self.model = model
        self.embedding_model = embedding_model
        self.timeout = timeout
        self.reply_tokens = reply_tokens
        self.headers = {"Accept": "application/json"}
        if key:
            self.headers["Authorization"] = f"Bearer {key}"

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelReply:
        payload = {
            "model": self.model,
            "messages": [serialize_message(message) for message in messages],
            "max_tokens": self.reply_tokens,
        }
        if tools:
            payload["tools"] = [serialize_tool(tool) for tool in tools]
        data = await asyncio.to_thread(self._post, "/chat/completions", payload)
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
                int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0),
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise GatewayError("Шлюз вернул некорректный ответ chat/completions") from None

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if not texts:
            return []
        if not self.embedding_model:
            raise GatewayError("Модель для embeddings не настроена")
        data = await asyncio.to_thread(
            self._post, "/embeddings", {"model": self.embedding_model, "input": list(texts)}
        )
        try:
            rows = sorted(data["data"], key=lambda item: item["index"])
            if [item["index"] for item in rows] != list(range(len(texts))):
                raise ValueError("Некорректный набор embeddings")
            return [[float(value) for value in item["embedding"]] for item in rows]
        except (KeyError, TypeError, ValueError):
            raise GatewayError("Шлюз вернул некорректный ответ embeddings") from None

    def _post(self, path: str, payload: dict) -> dict:
        try:
            with http_open(
                self.base_url + path, timeout=self.timeout, payload=payload, headers=self.headers
            ) as response:
                data = read_json(response)
        except HTTPRequestError as error:
            raise GatewayError(f"LLM-шлюз: {error}") from error
        if not isinstance(data, dict):
            raise GatewayError("LLM-шлюз вернул ответ неожиданного формата")
        return data

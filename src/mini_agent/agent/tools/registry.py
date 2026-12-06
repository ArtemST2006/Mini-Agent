import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from opentelemetry.trace import StatusCode

from mini_agent.contracts import Tool, ToolCall, ToolSpec
from mini_agent.observability.tracing import span


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        name = tool.spec.name
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
            raise ValueError(f"Недопустимое имя инструмента: {name}")
        if name in self._tools:
            raise ValueError(f"Инструмент уже зарегистрирован: {name}")
        self._tools[name] = tool

    def specs(self) -> list[ToolSpec]:
        return [tool.spec for tool in self._tools.values()]

    async def execute(self, call: ToolCall) -> str:
        with span("tool.execute", {"tool.name": call.name, "tool.call_id": call.id}) as current:
            try:
                tool = self._tools.get(call.name)
                if tool is None:
                    raise ValueError(f"Инструмент недоступен: {call.name}")
                return await tool.execute(call.arguments)
            except (ValueError, OSError, RuntimeError) as error:
                current.set_attribute("error.type", type(error).__name__)
                current.set_status(StatusCode.ERROR)
                return json.dumps({"error": str(error)}, ensure_ascii=False)


@dataclass(frozen=True)
class NativeTool:
    spec: ToolSpec
    handler: Callable[..., object]

    async def execute(self, arguments: dict[str, object]) -> str:
        schema = self.spec.parameters
        properties = schema["properties"]
        required = schema["required"]
        if extra := arguments.keys() - properties.keys():
            raise ValueError(f"Неизвестные аргументы: {', '.join(sorted(extra))}")
        if missing := set(required) - arguments.keys():
            raise ValueError(f"Укажите аргументы: {', '.join(sorted(missing))}")
        for name, value in arguments.items():
            expected = properties[name]["type"]
            if type(value) is not {"string": str, "integer": int}[expected]:
                raise ValueError(f"Аргумент {name} должен иметь тип {expected}")
        result = await asyncio.to_thread(self.handler, **arguments)
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)


def native_tool(
    name: str,
    description: str,
    handler: Callable[..., object],
    *,
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
    integers: tuple[str, ...] = (),
) -> NativeTool:
    properties = dict.fromkeys((*required, *optional), {"type": "string"})
    properties.update(dict.fromkeys(integers, {"type": "integer"}))
    parameters = {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }
    return NativeTool(ToolSpec(name, description, parameters), handler)

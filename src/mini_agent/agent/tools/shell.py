"""Нативный инструмент запуска команд через Sandbox."""

import json
from dataclasses import asdict

from opentelemetry.trace import StatusCode

from mini_agent.contracts import Sandbox, ToolSpec
from mini_agent.observability.tracing import span


class ShellTool:
    spec = ToolSpec(
        name="shell",
        description="Выполнить команду в контейнерной песочнице.",
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "shell": {"type": "string", "enum": ["bash", "pwsh"]},
            },
            "required": ["command", "shell"],
            "additionalProperties": False,
        },
    )

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox

    async def execute(self, arguments: dict[str, object]) -> str:
        if arguments.keys() != {"command", "shell"}:
            raise ValueError("Укажите command и shell")
        command = arguments["command"]
        shell = arguments["shell"]
        if not isinstance(command, str) or not command.strip() or "\0" in command:
            raise ValueError("Команда должна быть непустой строкой без нулевых символов")
        if shell != "bash" and shell != "pwsh":
            raise ValueError("Поддерживаются оболочки bash и pwsh")
        with span("sandbox.run", {"shell.name": shell}) as current:
            result = await self.sandbox.run(command, shell)
            current.set_attribute("process.exit.code", result.exit_code)
            if result.exit_code != 0:
                current.set_status(StatusCode.ERROR)
        return json.dumps(asdict(result), ensure_ascii=False)

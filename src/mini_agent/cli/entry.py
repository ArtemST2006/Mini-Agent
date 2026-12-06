"""Локальный разговор с ядром «Mini-Agent»."""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import uuid4

from mini_agent import PROJECT_NAME, __version__
from mini_agent.agent.loop import Agent
from mini_agent.app import build_app
from mini_agent.config.schema import load_settings
from mini_agent.contracts import Task


async def _answer(agent: Agent, text: str, session_id: str) -> None:
    task = Task(uuid4().hex, session_id, "cli", text)
    answer = await agent.run(task)
    print(f"{PROJECT_NAME}> {answer}")


async def _run(args: argparse.Namespace) -> None:
    settings = load_settings(args.config, args.workspace)
    async with build_app(settings) as agent:
        if args.command == "ask":
            await _answer(agent, args.message, args.session)
            return

        print(f"{PROJECT_NAME} — чат. Введите /exit для выхода.")
        while True:
            try:
                text = input("Вы> ").strip()
            except EOFError:
                return
            if text == "/exit":
                return
            if text:
                try:
                    await _answer(agent, text, args.session)
                except (OSError, ValueError, RuntimeError) as error:
                    print(f"{PROJECT_NAME}: {error}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mini-agent",
        description=f"{PROJECT_NAME} — персональный ассистент.",
    )
    parser.add_argument("--version", action="version", version=f"{PROJECT_NAME} {__version__}")
    parser.add_argument("--config", type=Path, help="Путь к файлу TOML")
    parser.add_argument("--workspace", type=Path, help="Рабочая папка ассистента")
    parser.add_argument("--session", default="local", help="Идентификатор сессии CLI")
    commands = parser.add_subparsers(dest="command")
    ask = commands.add_parser("ask", help="Отправить один запрос")
    ask.add_argument("message", help="Текст запроса")
    commands.add_parser("chat", help="Открыть интерактивный чат")

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError) as error:
        print(f"{PROJECT_NAME}: {error}", file=sys.stderr)
        return 1
    return 0

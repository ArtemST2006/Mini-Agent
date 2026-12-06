"""CLI «Mini-Agent» и запуск общего харнесса."""

import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

from mini_agent import PROJECT_NAME, __version__
from mini_agent.app import Harness, build_harness, build_reminders, create_gateway
from mini_agent.bus.queue import TERMINAL_STATES
from mini_agent.bus.worker import POLL_INTERVAL
from mini_agent.channels.telegram import TelegramChannel
from mini_agent.config.schema import Settings, load_settings
from mini_agent.cron.service import ReminderService
from mini_agent.observability.logging import configure_logging
from mini_agent.observability.tracing import configure_tracing
from mini_agent.observability.usage import UsageStore


async def _answer(app: Harness, text: str, session_id: str) -> bool:
    task = await app.queue.enqueue(session_id, "cli", text)
    while True:
        result = await app.queue.get_result(task.id)
        if result is not None and result.state in TERMINAL_STATES:
            stream = sys.stdout if result.state == "done" else sys.stderr
            print(f"{PROJECT_NAME}> {result.text}", file=stream)
            return result.state == "done"
        if not await app.worker.run_once():
            await asyncio.sleep(POLL_INTERVAL)


async def _telegram(app: Harness, settings: Settings) -> None:
    telegram = settings.telegram
    if not telegram.token or telegram.owner_id is None:
        raise ValueError("Задайте токен Telegram-бота и ID владельца из channels.telegram")
    channel = TelegramChannel(
        app.queue,
        token=telegram.token,
        owner_id=telegram.owner_id,
        session_id=telegram.session_id,
        reminders=app.reminders,
    )
    stop = asyncio.Event()
    worker = asyncio.create_task(app.worker.run(stop))
    channel_task = asyncio.create_task(channel.start())
    try:
        print(f"{PROJECT_NAME} — Telegram, общая сессия {telegram.session_id}.", flush=True)
        await asyncio.gather(worker, channel_task)
    finally:
        stop.set()
        channel_task.cancel()
        await asyncio.gather(worker, channel_task, return_exceptions=True)


async def _run(args: argparse.Namespace) -> int:
    settings = load_settings(args.config, args.workspace, env_file=args.env_file)
    if args.command == "remind":
        item = build_reminders(settings).schedule(args.message, args.at, args.repeat)
        print(f"Напоминание {item['id']} назначено на {item['at']}.")
        return 0
    if args.command == "reminders":

        async def print_reminder(text: str) -> None:
            print(text, flush=True)

        print(f"{PROJECT_NAME} — ожидание напоминаний. Ctrl+C для выхода.", flush=True)
        with configure_logging(), configure_tracing(settings.observability.otlp_endpoint):
            await ReminderService(build_reminders(settings)).run(print_reminder)
        return 0
    if args.command == "usage":
        print(UsageStore(settings.database).report())
        return 0
    if args.command == "doctor":
        models = await create_gateway(settings).models()
        expected = {settings.gateway.model, settings.gateway.embedding_model} - {""}
        if missing := expected - models:
            raise RuntimeError(f"Ключу шлюза недоступны модели: {', '.join(sorted(missing))}")
        print(f"{PROJECT_NAME}. Шлюз доступен. Модели: {', '.join(sorted(expected))}.")
        return 0

    with configure_logging(), configure_tracing(settings.observability.otlp_endpoint):
        async with build_harness(settings) as app:
            if args.command == "telegram":
                await _telegram(app, settings)
                return 0
            if args.command == "ask":
                return 0 if await _answer(app, args.message, args.session) else 1

            print(f"{PROJECT_NAME} — чат. Введите /exit для выхода.")
            while True:
                try:
                    text = input("Вы> ").strip()
                except EOFError:
                    return 0
                if text == "/exit":
                    return 0
                if text:
                    await _answer(app, text, args.session)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mini-agent",
        description=f"{PROJECT_NAME} — персональный ассистент.",
    )
    parser.add_argument("--version", action="version", version=f"{PROJECT_NAME} {__version__}")
    parser.add_argument("--config", type=Path, help="Путь к файлу TOML")
    parser.add_argument("--env-file", type=Path, help="Путь к файлу окружения, по умолчанию .env")
    parser.add_argument("--workspace", type=Path, help="Рабочая папка ассистента")
    parser.add_argument("--session", default="local", help="Идентификатор сессии CLI")
    commands = parser.add_subparsers(dest="command")
    ask = commands.add_parser("ask", help="Отправить один запрос")
    ask.add_argument("message", help="Текст запроса")
    commands.add_parser("chat", help="Открыть интерактивный чат")
    commands.add_parser("telegram", help="Запустить Telegram-бота и worker")
    commands.add_parser("doctor", help="Проверить URL шлюза, ключ и алиасы")
    commands.add_parser("usage", help="Показать локальный учёт расхода шлюза")
    remind = commands.add_parser("remind", help="Запланировать напоминание без модели")
    remind.add_argument("message", help="Текст напоминания")
    remind.add_argument("--at", required=True, help="Дата и время в ISO 8601")
    remind.add_argument("--repeat", choices=("once", "daily", "weekly"), default="once")
    commands.add_parser("reminders", help="Принимать напоминания в терминале")

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        print(f"{PROJECT_NAME}: {error}", file=sys.stderr)
        return 1

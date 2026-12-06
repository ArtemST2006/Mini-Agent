"""Сборка ядра и общих сервисов харнесса."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass

from mini_agent.agent.context import ContextManager
from mini_agent.agent.loop import Agent
from mini_agent.agent.memory import VectorMemory
from mini_agent.agent.tools.mcp import MCPClient, MCPError, MCPTool
from mini_agent.agent.tools.registry import ToolRegistry
from mini_agent.agent.tools.shell import ShellTool
from mini_agent.agent.tools.workspace import WorkspaceTools
from mini_agent.bus.queue import PersistentTaskQueue
from mini_agent.bus.worker import TaskWorker
from mini_agent.config.schema import Settings
from mini_agent.contracts import ConversationStore, LLMGateway, LongTermMemory, Sandbox
from mini_agent.cron.service import ReminderService, ReminderStore
from mini_agent.dates import timezone
from mini_agent.execution.sandbox import DockerSandbox
from mini_agent.gateway.client import ProxyGateway
from mini_agent.integrations.tools import register_assistant_tools
from mini_agent.observability.usage import UsageStore
from mini_agent.session.history import ConversationRepository

logger = logging.getLogger(__name__)


def create_gateway(settings: Settings, usage: UsageStore | None = None) -> ProxyGateway:
    return ProxyGateway(**asdict(settings.gateway), reply_tokens=settings.reply_tokens, usage=usage)


@asynccontextmanager
async def build_app(
    settings: Settings,
    *,
    gateway: LLMGateway | None = None,
    conversations: ConversationStore | None = None,
    sandbox: Sandbox | None = None,
    memory: LongTermMemory | None = None,
    reminders: ReminderStore | None = None,
) -> AsyncIterator[Agent]:
    if gateway is None:
        gateway = create_gateway(settings, UsageStore(settings.database))
    if conversations is None:
        conversations = ConversationRepository(settings.database)
    if sandbox is None:
        sandbox = DockerSandbox(settings.workspace, **asdict(settings.sandbox))

    context = ContextManager(
        gateway, context_budget=settings.context_budget, reply_tokens=settings.reply_tokens
    )
    tools = ToolRegistry()
    workspace = WorkspaceTools(settings.workspace)
    workspace.register(tools)
    tools.register(ShellTool(sandbox))
    if reminders is None:
        reminders = build_reminders(settings)
    register_assistant_tools(tools, settings.integrations, reminders)

    clients = []
    try:
        for server in settings.mcp:
            client = MCPClient(server.url, token=server.token, timeout=server.timeout)
            clients.append(client)
            discovered = await client.list_tools()
            if server.tools is not None:
                missing = set(server.tools) - {tool.name for tool in discovered}
                if missing:
                    names = ", ".join(sorted(missing))
                    raise MCPError(f"Сервер {server.name} не предоставил инструменты: {names}")
            for spec in discovered:
                if server.tools is None or spec.name in server.tools:
                    tools.register(MCPTool.from_spec(server.name, spec, client))

        yield Agent(
            gateway,
            conversations,
            context,
            tools,
            system_prompt=workspace.system_prompt,
            max_steps=settings.max_steps,
            memory=memory,
        )
    finally:
        for client in reversed(clients):
            try:
                await client.close()
            except MCPError as error:
                logger.warning("mcp.close_error", extra={"error_type": type(error).__name__})


def build_reminders(settings: Settings) -> ReminderStore:
    return ReminderStore(settings.database, timezone(settings.integrations.timezone))


@dataclass(frozen=True)
class Harness:
    queue: PersistentTaskQueue
    worker: TaskWorker
    reminders: ReminderService


@asynccontextmanager
async def build_harness(settings: Settings) -> AsyncIterator[Harness]:
    queue = PersistentTaskQueue(settings.database)
    gateway = create_gateway(settings, UsageStore(settings.database))
    model = settings.gateway.embedding_model
    memory = VectorMemory(gateway, settings.database, model=model) if model else None
    reminders = build_reminders(settings)
    async with build_app(settings, gateway=gateway, memory=memory, reminders=reminders) as agent:
        yield Harness(queue, TaskWorker(queue, agent, memory), ReminderService(reminders))

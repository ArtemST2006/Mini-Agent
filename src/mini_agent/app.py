"""Сборка ядра для локального запуска и точка подключения harness."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path  # <-- ДОБАВЛЕНО: для работы с путями

from mini_agent.agent.context import ContextManager
from mini_agent.agent.loop import Agent
from mini_agent.agent.tools.mcp import MCPClient, MCPError, MCPTool
from mini_agent.agent.tools.registry import ToolRegistry
from mini_agent.agent.tools.shell import ShellTool
from mini_agent.agent.tools.workspace import WorkspaceTools
from mini_agent.config.schema import Settings
from mini_agent.contracts import ConversationStore, LLMGateway, Sandbox
from mini_agent.execution.sandbox import DockerSandbox
from mini_agent.gateway.client import ProxyGateway
# ИЗМЕНЕНО: импортируем наш новый класс вместо InMemoryConversationStore
from mini_agent.session.history import ConversationRepository

logger = logging.getLogger(__name__)

 
@asynccontextmanager
async def build_app(
    settings: Settings,
    *,
    gateway: LLMGateway | None = None,
    conversations: ConversationStore | None = None,
    sandbox: Sandbox | None = None,
) -> AsyncIterator[Agent]:
    if gateway is None:
        gateway = ProxyGateway(**asdict(settings.gateway), reply_tokens=settings.reply_tokens)
    
    # ИЗМЕНЕНО: используем ConversationRepository с путём из настроек
    if conversations is None:
        db_path = Path(settings.database)
        conversations = ConversationRepository(db_path)
        
    if sandbox is None:
        sandbox = DockerSandbox(settings.workspace, **asdict(settings.sandbox))

    context = ContextManager(
        gateway, context_budget=settings.context_budget, reply_tokens=settings.reply_tokens
    )
    tools = ToolRegistry()
    workspace = WorkspaceTools(settings.workspace)
    workspace.register(tools)
    tools.register(ShellTool(sandbox))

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
            gateway, conversations, context, tools,
            system_prompt=workspace.system_prompt, max_steps=settings.max_steps,
        )
    finally:
        for client in reversed(clients):
            try:
                await client.close()
            except MCPError as error:
                logger.warning("Не удалось закрыть сессию MCP: %s", error)
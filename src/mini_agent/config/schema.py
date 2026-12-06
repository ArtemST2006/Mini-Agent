"""Настройки локального запуска ядра."""

import math
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class GatewaySettings:
    base_url: str = "http://127.0.0.1:4000/v1"
    model: str = "assistant"
    embedding_model: str = ""
    key: str = field(default="", repr=False)
    timeout: float = 90


@dataclass(frozen=True)
class SandboxSettings:
    linux_image: str = "ubuntu:24.04"
    windows_image: str = ""
    linux_powershell_image: str = ""
    timeout: float = 30
    max_output: int = 16_000


@dataclass(frozen=True)
class MCPSettings:
    name: str
    url: str
    token: str = field(default="", repr=False)
    tools: tuple[str, ...] | None = None
    timeout: float = 30


@dataclass(frozen=True)
class Settings:
    workspace: Path = Path("workspace")
    database: str = "data/mini-agent.sqlite3"
    max_steps: int = 12
    context_budget: int = 24_000
    reply_tokens: int = 2048
    gateway: GatewaySettings = field(default_factory=GatewaySettings)
    sandbox: SandboxSettings = field(default_factory=SandboxSettings)
    mcp: tuple[MCPSettings, ...] = ()


def _text(table: dict, key: str, default: str = "") -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"Настройка {key} должна быть строкой")
    return value.strip()


def _positive(table: dict, key: str, default):
    value = table.get(key, default)
    types = (int,) if type(default) is int else (int, float)
    valid_type = type(value) in types
    finite = type(value) is not float or math.isfinite(value)
    if not valid_type or value <= 0 or not finite:
        raise ValueError(f"Настройка {key} должна быть положительным числом нужного типа")
    return value


def _table(data: dict, key: str) -> dict:
    table = data.get(key, {})
    if not isinstance(table, dict):
        raise ValueError(f"Настройка {key} должна быть таблицей TOML")
    return table


def _mcp_servers(data: dict) -> tuple[MCPSettings, ...]:
    servers = data.get("mcp", [])
    if not isinstance(servers, list):
        raise ValueError("Укажите серверы MCP в секциях [[mcp]]")
    settings = []
    names = set()
    for server in servers:
        if not isinstance(server, dict):
            raise ValueError("Каждую запись MCP нужно оформить в секции [[mcp]]")
        name, url = _text(server, "name"), _text(server, "url")
        if not name or not url or name in names:
            raise ValueError("Для каждого MCP-сервера нужны уникальное name и URL")
        names.add(name)
        token_env = _text(server, "token_env")
        token = os.environ.get(token_env, "")
        if token_env and not token:
            raise ValueError(f"Переменная {token_env} для MCP-сервера {name} не задана")
        tools = server.get("tools")
        if tools is not None and (
            not isinstance(tools, list) or not all(isinstance(tool, str) and tool for tool in tools)
        ):
            raise ValueError(f"Настройка tools для MCP-сервера {name} должна быть списком имён")
        settings.append(MCPSettings(
            name, url, token, None if tools is None else tuple(tools),
            _positive(server, "timeout", 30.0),
        ))
    return tuple(settings)


def load_settings(config: Path | None = None, workspace: Path | None = None) -> Settings:
    default_path = Path("config/local.toml")
    if config is None and default_path.is_file():
        config = default_path
    data = {}
    if config is not None:
        with config.open("rb") as stream:
            data = tomllib.load(stream)

    gateway = _table(data, "gateway")
    model = os.environ.get("MINI_AGENT_MODEL", _text(gateway, "model", "assistant")).strip()
    if not model:
        raise ValueError("Укажите имя модели, настроенное в LLM-шлюзе")
    key_env = _text(gateway, "key_env", "MINI_AGENT_GATEWAY_KEY")
    sandbox = _table(data, "sandbox")
    return Settings(
        workspace=workspace or Path(_text(data, "workspace", "workspace")),
        database=_text(data, "database", "data/mini-agent.sqlite3"),
        max_steps=_positive(data, "max_steps", 12),
        context_budget=_positive(data, "context_budget", 24_000),
        reply_tokens=_positive(data, "reply_tokens", 2048),
        gateway=GatewaySettings(
            base_url=os.environ.get(
                "MINI_AGENT_GATEWAY_URL", _text(gateway, "base_url", "http://127.0.0.1:4000/v1")
            ).strip(),
            model=model,
            embedding_model=os.environ.get(
                "MINI_AGENT_EMBEDDING_MODEL", _text(gateway, "embedding_model")
            ).strip(),
            key=os.environ.get(key_env, ""),
            timeout=_positive(gateway, "timeout", 90.0),
        ),
        sandbox=SandboxSettings(
            linux_image=_text(sandbox, "linux_image", "ubuntu:24.04"),
            windows_image=_text(sandbox, "windows_image"),
            linux_powershell_image=_text(sandbox, "linux_powershell_image"),
            timeout=_positive(sandbox, "timeout", 30.0),
            max_output=_positive(sandbox, "max_output", 16_000),
        ),
        mcp=_mcp_servers(data),
    )

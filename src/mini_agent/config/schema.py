"""Настройки локального запуска ядра."""

import math
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from mini_agent.execution.sandbox import DEFAULT_POWERSHELL_IMAGE
from mini_agent.http import validate_http_url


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
    linux_powershell_image: str = DEFAULT_POWERSHELL_IMAGE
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
class TelegramSettings:
    token: str = field(default="", repr=False)
    owner_id: int | None = None
    session_id: str = "local"


@dataclass(frozen=True)
class ObservabilitySettings:
    otlp_endpoint: str = ""


@dataclass(frozen=True)
class CalendarSettings:
    calendar_id: str = "primary"
    access_token: str = field(default="", repr=False)
    client_id: str = ""
    client_secret: str = field(default="", repr=False)
    refresh_token: str = field(default="", repr=False)


@dataclass(frozen=True)
class IntegrationSettings:
    timezone: str = "UTC"
    brave_key: str = field(default="", repr=False)
    calendar: CalendarSettings = field(default_factory=CalendarSettings)
    external_calendar_url: str = ""
    github_token: str = field(default="", repr=False)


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
    telegram: TelegramSettings = field(default_factory=TelegramSettings)
    observability: ObservabilitySettings = field(default_factory=ObservabilitySettings)
    integrations: IntegrationSettings = field(default_factory=IntegrationSettings)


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


def _mcp_servers(data: dict, env: Mapping[str, str]) -> tuple[MCPSettings, ...]:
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
        token = env.get(token_env, "")
        if token_env and not token:
            raise ValueError(f"Переменная {token_env} для MCP-сервера {name} не задана")
        tools = server.get("tools")
        if tools is not None and (
            not isinstance(tools, list) or not all(isinstance(tool, str) and tool for tool in tools)
        ):
            raise ValueError(f"Настройка tools для MCP-сервера {name} должна быть списком имён")
        settings.append(
            MCPSettings(
                name,
                url,
                token,
                None if tools is None else tuple(tools),
                _positive(server, "timeout", 30.0),
            )
        )
    return tuple(settings)


def _telegram_settings(data: dict, env: Mapping[str, str]) -> TelegramSettings:
    telegram = _table(_table(data, "channels"), "telegram")
    token_env = _text(telegram, "token_env", "MINI_AGENT_TELEGRAM_TOKEN")
    owner_env = _text(telegram, "owner_id_env", "MINI_AGENT_TELEGRAM_OWNER_ID")
    owner = env.get(owner_env, "").strip()
    token = env.get(token_env, "").strip()
    session = _text(telegram, "session_id", "local")
    if not session:
        raise ValueError("Укажите channels.telegram.session_id")
    if owner and (not owner.isascii() or not owner.isdecimal() or int(owner) < 1):
        raise ValueError(f"{owner_env} должен быть положительным Telegram ID владельца")
    if token and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError(f"{token_env} должен содержать токен бота Telegram")
    return TelegramSettings(token, int(owner) if owner else None, session)


def _integration_settings(data: dict, env: Mapping[str, str]) -> IntegrationSettings:
    integrations = _table(data, "integrations")
    calendar = _table(integrations, "calendar")
    return IntegrationSettings(
        timezone=env.get("MINI_AGENT_TIMEZONE", _text(integrations, "timezone", "UTC")).strip(),
        brave_key=env.get("MINI_AGENT_BRAVE_SEARCH_KEY", "").strip(),
        calendar=CalendarSettings(
            calendar_id=_text(calendar, "id", "primary"),
            access_token=env.get("MINI_AGENT_GOOGLE_ACCESS_TOKEN", "").strip(),
            client_id=env.get("MINI_AGENT_GOOGLE_CLIENT_ID", "").strip(),
            client_secret=env.get("MINI_AGENT_GOOGLE_CLIENT_SECRET", "").strip(),
            refresh_token=env.get("MINI_AGENT_GOOGLE_REFRESH_TOKEN", "").strip(),
        ),
        external_calendar_url=env.get(
            "MINI_AGENT_EXTERNAL_CALENDAR_URL", _text(integrations, "external_calendar_url")
        ).strip(),
        github_token=env.get("MINI_AGENT_GITHUB_TOKEN", "").strip(),
    )


def load_settings(
    config: Path | None = None,
    workspace: Path | None = None,
    *,
    env_file: Path | None = None,
) -> Settings:
    source = env_file if env_file is not None else Path(".env")
    if env_file is not None and not source.is_file():
        raise FileNotFoundError(f"Файл окружения не найден: {source}")
    file_values = (
        dotenv_values(source, encoding="utf-8-sig", interpolate=False) if source.is_file() else {}
    )
    env = {key: value for key, value in file_values.items() if value}
    env.update(os.environ)

    default_path = Path("config/local.toml")
    if config is None and default_path.is_file():
        config = default_path
    data = {}
    if config is not None:
        with config.open("rb") as stream:
            data = tomllib.load(stream)

    gateway = _table(data, "gateway")
    model = env.get("MINI_AGENT_MODEL", _text(gateway, "model", "assistant")).strip()
    if not model:
        raise ValueError("Укажите имя модели, настроенное в LLM-шлюзе")
    key_env = _text(gateway, "key_env", "MINI_AGENT_GATEWAY_KEY")
    sandbox = _table(data, "sandbox")
    database = _text(data, "database", "data/mini-agent.sqlite3")
    if not database:
        raise ValueError("Укажите путь к SQLite в database")
    otlp = env.get(
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        _text(_table(data, "observability"), "otlp_endpoint"),
    ).strip()
    if otlp:
        validate_http_url(otlp)
    return Settings(
        workspace=workspace or Path(_text(data, "workspace", "workspace")),
        database=database,
        max_steps=_positive(data, "max_steps", 12),
        context_budget=_positive(data, "context_budget", 24_000),
        reply_tokens=_positive(data, "reply_tokens", 2048),
        gateway=GatewaySettings(
            base_url=env.get(
                "MINI_AGENT_GATEWAY_URL", _text(gateway, "base_url", "http://127.0.0.1:4000/v1")
            ).strip(),
            model=model,
            embedding_model=env.get(
                "MINI_AGENT_EMBEDDING_MODEL", _text(gateway, "embedding_model")
            ).strip(),
            key=env.get(key_env, ""),
            timeout=_positive(gateway, "timeout", 90.0),
        ),
        sandbox=SandboxSettings(
            linux_image=_text(sandbox, "linux_image", "ubuntu:24.04"),
            windows_image=_text(sandbox, "windows_image"),
            linux_powershell_image=_text(
                sandbox, "linux_powershell_image", DEFAULT_POWERSHELL_IMAGE
            ),
            timeout=_positive(sandbox, "timeout", 30.0),
            max_output=_positive(sandbox, "max_output", 16_000),
        ),
        mcp=_mcp_servers(data, env),
        telegram=_telegram_settings(data, env),
        observability=ObservabilitySettings(otlp),
        integrations=_integration_settings(data, env),
    )

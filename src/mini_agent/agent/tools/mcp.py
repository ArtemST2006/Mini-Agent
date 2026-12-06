import asyncio
import json
import re
from dataclasses import dataclass
from hashlib import sha256
from itertools import count
from time import monotonic

from mini_agent import __version__
from mini_agent.contracts import ToolSpec
from mini_agent.http import (
    MAX_RESPONSE_BYTES,
    HTTPRequestError,
    http_open,
    read_json,
    validate_http_url,
)

MCP_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


class MCPError(RuntimeError):
    pass


class MCPClient:
    def __init__(self, url: str, *, token: str = "", timeout: float = 30) -> None:
        self.url = validate_http_url(url)
        self.timeout = timeout
        self._token = token
        self._protocol: str | None = None
        self._session_id: str | None = None
        self._has_tools = False
        self._ids = count(1)
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        async with self._lock:
            await self._initialize()

    async def list_tools(self) -> list[ToolSpec]:
        async with self._lock:
            await self._initialize()
            if not self._has_tools:
                return []
            tools = []
            cursors: set[str] = set()
            params: dict = {}
            while True:
                page = await self._request("tools/list", params)
                entries = page.get("tools")
                if not isinstance(entries, list):
                    raise MCPError("В tools/list отсутствует массив tools")
                for entry in entries:
                    if (
                        not isinstance(entry, dict)
                        or not isinstance(entry.get("name"), str)
                        or not entry["name"]
                        or not isinstance(entry.get("inputSchema"), dict)
                    ):
                        raise MCPError("Сервер MCP вернул некорректное описание инструмента")
                    description = entry.get("description") or entry["name"]
                    tools.append(ToolSpec(entry["name"], str(description), entry["inputSchema"]))
                cursor = page.get("nextCursor")
                if cursor is None:
                    return tools
                if not isinstance(cursor, str) or cursor in cursors or len(cursors) >= 100:
                    raise MCPError("Некорректная пагинация tools/list")
                cursors.add(cursor)
                params = {"cursor": cursor}

    async def call_tool(self, name: str, arguments: dict[str, object]) -> str:
        async with self._lock:
            await self._initialize()
            result = await self._request("tools/call", {"name": name, "arguments": arguments})
        return json.dumps(result, ensure_ascii=False)

    async def close(self) -> None:
        async with self._lock:
            try:
                if self._session_id:
                    await asyncio.to_thread(self._exchange, "DELETE", None)
            except HTTPRequestError as error:
                if error.status not in {404, 405}:
                    raise MCPError(f"Завершение сессии MCP: {error}") from error
            finally:
                self._reset()

    async def _initialize(self) -> None:
        if self._protocol is not None:
            return
        try:
            result = await self._request(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSIONS[0],
                    "capabilities": {},
                    "clientInfo": {"name": "mini-agent", "version": __version__},
                },
            )
            version = result.get("protocolVersion")
            capabilities = result.get("capabilities")
            if version not in MCP_PROTOCOL_VERSIONS or not isinstance(capabilities, dict):
                raise MCPError("Сервер MCP не согласовал поддерживаемую версию протокола")
            self._protocol = version
            self._has_tools = "tools" in capabilities
            await asyncio.to_thread(
                self._exchange, "POST", {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
        except HTTPRequestError as error:
            self._reset()
            raise MCPError(f"Инициализация MCP: {error}") from error
        except MCPError:
            self._reset()
            raise

    async def _request(self, method: str, params: dict) -> dict:
        request = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
        try:
            response = await asyncio.to_thread(self._exchange, "POST", request)
        except HTTPRequestError as error:
            if error.status == 404 and self._session_id:
                self._reset()
            raise MCPError(f"MCP {method}: {error}") from error
        if (
            not isinstance(response, dict)
            or response.get("jsonrpc") != "2.0"
            or response.get("id") != request["id"]
        ):
            raise MCPError("Сервер MCP вернул ответ с неверным JSON-RPC id или версией")
        if "error" in response:
            error = response["error"]
            detail = error.get("message") if isinstance(error, dict) else error
            detail = detail or "неизвестная ошибка"
            raise MCPError(f"MCP {method}: {detail}")
        result = response.get("result")
        if not isinstance(result, dict):
            raise MCPError("В ответе MCP отсутствует JSON-RPC result")
        return result

    def _exchange(self, method: str, payload: dict | None):
        headers = {"Accept": "application/json, text/event-stream"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._protocol:
            headers["MCP-Protocol-Version"] = self._protocol
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        with http_open(
            self.url, timeout=self.timeout, method=method, payload=payload, headers=headers
        ) as response:
            if payload is None or "id" not in payload:
                return None
            if payload["method"] == "initialize":
                session = response.headers.get("Mcp-Session-Id")
                if session is not None and not re.fullmatch(r"[!-~]+", session):
                    raise MCPError("Сервер вернул недопустимый MCP session ID")
                self._session_id = session
            if response.headers.get_content_type() == "text/event-stream":
                return self._read_event(response, payload["id"], self.timeout)
            return read_json(response)

    @staticmethod
    def _read_event(response, request_id: int, timeout: float) -> dict:
        chunks = []
        remaining = MAX_RESPONSE_BYTES
        deadline = monotonic() + timeout
        while remaining > 0:
            line = response.readline(remaining + 1)
            remaining -= len(line)
            if monotonic() > deadline:
                raise MCPError("Истёк тайм-аут ответа MCP")
            if remaining < 0 or not line:
                break
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                chunks.append(line[5:].removeprefix(b" "))
            if not line and chunks:
                data = b"\n".join(chunks)
                chunks.clear()
                if not data.strip():
                    continue
                try:
                    payload = json.loads(data)
                except ValueError:
                    raise MCPError("Сервер вернул некорректное SSE-событие") from None
                if isinstance(payload, dict) and payload.get("id") == request_id:
                    return payload
        raise MCPError("Поток MCP завершился без ответа или превысил лимит")

    def _reset(self) -> None:
        self._protocol = None
        self._session_id = None
        self._has_tools = False


@dataclass(frozen=True)
class MCPTool:
    spec: ToolSpec
    client: MCPClient
    remote_name: str

    @classmethod
    def from_spec(cls, server: str, spec: ToolSpec, client: MCPClient):
        qualified = f"{server}__{spec.name}"
        local_name = re.sub(r"[^a-zA-Z0-9_-]", "_", qualified)
        if local_name != qualified or len(local_name) > 64:
            suffix = sha256(qualified.encode()).hexdigest()[:10]
            local_name = f"{local_name[:53]}_{suffix}"
        return cls(ToolSpec(local_name, spec.description, spec.parameters), client, spec.name)

    async def execute(self, arguments: dict[str, object]) -> str:
        return await self.client.call_tool(self.remote_name, arguments)

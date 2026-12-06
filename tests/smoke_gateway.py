"""Проверка Mini-Agent через настоящий LiteLLM с локальным провайдером."""

import argparse
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

GATEWAY = "http://127.0.0.1:4000"
MCP_URL = "http://127.0.0.1:8090/mcp"
JAEGER = "http://127.0.0.1:16686"
OTLP_ENDPOINT = "http://127.0.0.1:4318/v1/traces"
SMOKE_KEY = "sk-mini-agent-smoke-local"


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/mcp":
            self._mcp(body)
            return
        model = body.get("model")
        if self.path == "/v1/embeddings" and model == "text-embedding-3-small":
            answer = {
                "data": [
                    {"object": "embedding", "index": index, "embedding": [1.0, 0.1, 0.0]}
                    for index, _ in enumerate(body["input"])
                ],
                "model": model,
                "object": "list",
                "usage": {"prompt_tokens": 10, "total_tokens": 10},
            }
        elif self.path == "/v1/chat/completions" and model == "gpt-4o-mini":
            answer = self._completion(model, body["messages"])
        else:
            self.send_error(404)
            return
        self._reply(200, json.dumps(answer, ensure_ascii=False).encode())

    def do_DELETE(self):
        if self.path == "/mcp" and self.headers.get("Mcp-Session-Id") == "qa-session":
            self._reply(204, b"")
        else:
            self.send_error(404)

    def _reply(self, status, response, content_type="application/json", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(response)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if response:
            self.wfile.write(response)

    def _mcp(self, body):
        method = body["method"]
        headers = {}
        content_type = "application/json"
        if method == "initialize":
            headers = {"Mcp-Session-Id": "qa-session"}
            result = {
                "protocolVersion": body["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mini-agent-smoke", "version": "1"},
            }
        elif (
            self.headers.get("Mcp-Session-Id") != "qa-session"
            or self.headers.get("MCP-Protocol-Version") != "2025-11-25"
        ):
            self.send_error(400)
            return
        elif method == "notifications/initialized":
            self._reply(202, b"")
            return
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "echo",
                        "description": "Вернуть проверочное сообщение",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                            "required": ["text"],
                        },
                    }
                ]
            }
        elif method == "tools/call" and body["params"]["name"] == "echo":
            result = {"content": [{"type": "text", "text": body["params"]["arguments"]["text"]}]}
            content_type = "text/event-stream"
        else:
            self.send_error(400)
            return
        data = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
        response = b"data: " + data + b"\n\n" if content_type == "text/event-stream" else data
        self._reply(200, response, content_type, headers)

    @staticmethod
    def _completion(model, messages):
        last = messages[-1]
        text = last["content"]
        message = {"role": "assistant", "content": "Проверка успешна."}
        finish = "stop"
        calls = []
        if messages[0]["content"].startswith("Сожми журнал"):
            message["content"] = "QA: сводка сохранена"
        elif last["role"] == "tool":
            if last["tool_call_id"] == "qa-skill":
                assert "note.txt" in messages[-3]["content"]
                assert "Корневое правило" in messages[-2]["content"]
                assert "Вложенное правило" in messages[-2]["content"]
                assert "Инструкция скилла smoke" in text
                calls = [
                    _tool("qa-edit", "edit_file", path="examples/note.txt", old="ДО", new="ПОСЛЕ")
                ]
            else:
                message["content"] = text
        elif text == "Проверь песочницу":
            calls = [_tool("qa-bash", "shell", shell="bash", command="pwd")]
        elif text == "Проверь PowerShell":
            calls = [
                _tool(
                    "qa-pwsh",
                    "shell",
                    shell="pwsh",
                    command="$PSVersionTable.PSVersion.Major\n(Get-Location).Path",
                )
            ]
        elif text == "Проверь рабочие файлы":
            calls = [
                _tool("qa-tree", "list_tree", path=".", depth=2),
                _tool("qa-rules", "read_instructions", path="examples/note.txt"),
                _tool("qa-skill", "load_skill", name="smoke-skill"),
            ]
        elif text == "Проверь MCP":
            calls = [_tool("qa-mcp", "smoke__echo", text="Данные из MCP")]
        elif text == "Проверь compaction":
            assert any("QA: сводка сохранена" in (row["content"] or "") for row in messages)
            message["content"] = "Сводка дошла до модели."
        elif "память" in text and "чёрный чай" in messages[0]["content"]:
            message["content"] = "Ты предпочитаешь чёрный чай."
        if calls:
            message.update(content=None, tool_calls=calls)
            finish = "tool_calls"
        return {
            "id": "chatcmpl-demo",
            "model": model,
            "object": "chat.completion",
            "created": int(time.time()),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        }


def _tool(call_id, tool_name, **arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": tool_name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }


def request(url, key=None, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    with urlopen(Request(url, data=data, headers=headers), timeout=5) as response:
        return json.load(response)


def wait_until(callback, failure, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := callback():
            return result
        time.sleep(0.5)
    raise RuntimeError(failure)


def ready():
    try:
        request(f"{GATEWAY}/v1/models", SMOKE_KEY)
    except URLError:
        return False
    return True


def cli(key, config, *args):
    return subprocess.check_output(
        [
            sys.executable,
            "-m",
            "mini_agent",
            "--config",
            str(config),
            "--env-file",
            str(config.with_suffix(".env")),
            *args,
        ],
        env={
            **os.environ,
            "MINI_AGENT_GATEWAY_KEY": key,
            "MINI_AGENT_GATEWAY_URL": f"{GATEWAY}/v1",
            "MINI_AGENT_MODEL": "assistant",
            "MINI_AGENT_EMBEDDING_MODEL": "assistant-embedding",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": OTLP_ENDPOINT,
            "PYTHONIOENCODING": "utf-8",
        },
        encoding="utf-8",
    )


def check_cli_and_traces():
    from mini_agent.contracts import Message
    from mini_agent.session.history import ConversationRepository

    key = request(
        f"{GATEWAY}/key/generate",
        SMOKE_KEY,
        {
            "models": ["assistant", "assistant-embedding"],
            "max_budget": 1.0,
        },
    )["key"]
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        config = root / "smoke.toml"
        config.with_suffix(".env").touch()
        database = root / "smoke.sqlite3"
        workspace = root / "workspace"
        examples = workspace / "examples"
        examples.mkdir(parents=True)
        (workspace / "AGENTS.md").write_text("Корневое правило", encoding="utf-8")
        (examples / "AGENTS.md").write_text("Вложенное правило", encoding="utf-8")
        note = examples / "note.txt"
        note.write_text("ДО", encoding="utf-8")
        skill = workspace / "skills" / "smoke-skill"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: smoke-skill\ndescription: Локальная проверка\n---\n"
            "Инструкция скилла smoke\n",
            encoding="utf-8",
        )
        config.write_text(
            f"database = {json.dumps(str(database))}\n"
            f"workspace = {json.dumps(str(workspace))}\n"
            '[gateway]\nembedding_model = "assistant-embedding"\n'
            f'[observability]\notlp_endpoint = "{OTLP_ENDPOINT}"\n'
            f'[[mcp]]\nname = "smoke"\nurl = "{MCP_URL}"\n',
            encoding="utf-8",
        )
        doctor = cli(key, config, "doctor")
        assert "assistant-embedding" in doctor
        sandbox = cli(key, config, "ask", "Проверь песочницу")
        result = json.loads(sandbox.removeprefix("Mini-Agent> "))
        assert result.get("exit_code") == 0 and result["stdout"].strip() == "/workspace", result
        powershell = cli(key, config, "ask", "Проверь PowerShell")
        result = json.loads(powershell.removeprefix("Mini-Agent> "))
        assert result.get("exit_code") == 0, result
        version, directory = result["stdout"].splitlines()
        assert int(version) >= 7 and directory == "/workspace", result
        cli(key, config, "ask", "Проверь рабочие файлы")
        assert note.read_text(encoding="utf-8") == "ПОСЛЕ"
        mcp = cli(key, config, "ask", "Проверь MCP")
        assert "Данные из MCP" in mcp
        asyncio.run(
            ConversationRepository(database).save_context(
                "compact",
                [Message("user", "Старый журнал " * 3000), Message("assistant", "Записано")],
            )
        )
        compacted = cli(key, config, "--session", "compact", "ask", "Проверь compaction")
        assert "Сводка дошла до модели" in compacted
        cli(key, config, "ask", "/remember Мне нравится чёрный чай")
        answer = cli(key, config, "--session", "other", "ask", "Проверь память")
        assert "Ты предпочитаешь чёрный чай" in answer
        with closing(sqlite3.connect(database)) as connection:
            rows = connection.execute(
                "SELECT operation, call_id, input_tokens, cost_usd, trace_id FROM gateway_usage"
            ).fetchall()

    assert len(rows) >= 14 and all(all(row) for row in rows), rows
    assert {row[0] for row in rows} == {"chat/completions", "embeddings"}

    def has_trace(trace_id):
        try:
            trace = request(f"{JAEGER}/api/traces/{trace_id}")["data"]
        except URLError:
            return False
        return bool(trace) and any(
            span["operationName"] == "task.run" for span in trace[0]["spans"]
        )

    for trace_id in {row[-1] for row in rows}:
        wait_until(
            lambda trace_id=trace_id: has_trace(trace_id),
            "Jaeger не получил трассу задачи",
            timeout=15,
        )
    print("CLI, Bash, PowerShell, файлы, AGENTS.md, SKILL.md и MCP проверены.", flush=True)
    print("Compaction, память, токены, стоимость и трассы проверены.", flush=True)


def check_budget():
    key = request(
        f"{GATEWAY}/key/generate",
        SMOKE_KEY,
        {
            "models": ["assistant"],
            "max_budget": 0.00000001,
        },
    )["key"]
    chat = {"model": "assistant", "messages": [{"role": "user", "content": "Проверка бюджета"}]}
    request(f"{GATEWAY}/v1/chat/completions", key, chat)

    def rejected():
        info = request(f"{GATEWAY}/key/info?key={key}", SMOKE_KEY)["info"]
        if info["spend"] <= info["max_budget"]:
            return False
        try:
            request(f"{GATEWAY}/v1/chat/completions", key, chat)
        except HTTPError as error:
            if "budget" in error.read().decode().lower():
                return error.code
            raise
        return False

    status = wait_until(rejected, "LiteLLM не отклонил запрос после исчерпания бюджета")
    print(f"Ключ с исчерпанным бюджетом отклонён, HTTP {status}.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("provider", "check"))
    parser.add_argument("--bind", default="127.0.0.1", help="Адрес подставного провайдера")
    args = parser.parse_args()
    if args.mode == "provider":
        with ThreadingHTTPServer((args.bind, 8090), Provider) as server:
            server.serve_forever()
    else:
        wait_until(ready, "Тестовый LiteLLM недоступен на порту 4000")
        check_cli_and_traces()
        check_budget()


if __name__ == "__main__":
    main()

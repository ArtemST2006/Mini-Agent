"""Проверка Mini-Agent через настоящий LiteLLM с локальным провайдером."""

import argparse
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
JAEGER = "http://127.0.0.1:16686"
OTLP_ENDPOINT = "http://127.0.0.1:4318/v1/traces"
SMOKE_KEY = "sk-mini-agent-smoke-local"


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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
        response = json.dumps(answer, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    @staticmethod
    def _completion(model, messages):
        last = messages[-1]
        message = {"role": "assistant", "content": "Проверка успешна."}
        finish = "stop"
        if last["role"] == "tool":
            message["content"] = last["content"]
        elif "песочницу" in last["content"]:
            message.update(
                content=None,
                tool_calls=[
                    {
                        "id": "test-command",
                        "type": "function",
                        "function": {
                            "name": "shell",
                            "arguments": json.dumps({"shell": "bash", "command": "pwd"}),
                        },
                    }
                ],
            )
            finish = "tool_calls"
        elif "память" in last["content"] and "чёрный чай" in messages[0]["content"]:
            message["content"] = "Ты предпочитаешь чёрный чай."
        return {
            "id": "chatcmpl-demo",
            "model": model,
            "object": "chat.completion",
            "created": int(time.time()),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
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
        [sys.executable, "-m", "mini_agent", "--config", str(config), *args],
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
    key = request(
        f"{GATEWAY}/key/generate",
        SMOKE_KEY,
        {
            "models": ["assistant", "assistant-embedding"],
            "max_budget": 1.0,
        },
    )["key"]
    with TemporaryDirectory() as temporary:
        config = Path(temporary) / "smoke.toml"
        database = Path(temporary) / "smoke.sqlite3"
        config.write_text(
            f"database = {json.dumps(str(database))}\n"
            '[gateway]\nembedding_model = "assistant-embedding"\n'
            f'[observability]\notlp_endpoint = "{OTLP_ENDPOINT}"\n',
            encoding="utf-8",
        )
        doctor = cli(key, config, "doctor")
        assert "assistant-embedding" in doctor
        sandbox = cli(key, config, "ask", "Проверь песочницу")
        result = json.loads(sandbox.removeprefix("Mini-Agent> "))
        assert result["exit_code"] == 0 and result["stdout"].strip() == "/workspace", result
        cli(key, config, "ask", "/remember Мне нравится чёрный чай")
        answer = cli(key, config, "--session", "other", "ask", "Проверь память")
        assert "Ты предпочитаешь чёрный чай" in answer
        with closing(sqlite3.connect(database)) as connection:
            rows = connection.execute(
                "SELECT operation, call_id, input_tokens, cost_usd, trace_id FROM gateway_usage"
            ).fetchall()

    assert len(rows) == 5 and all(all(row) for row in rows), rows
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
    print("CLI, Docker, память, токены, стоимость и трассы проверены.", flush=True)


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

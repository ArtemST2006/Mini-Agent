import io
import json
import os
from contextlib import redirect_stdout
from email.message import Message as Headers
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from mini_agent.cli.entry import main
from mini_agent.config.schema import load_settings
from mini_agent.contracts import Message
from mini_agent.gateway.client import GatewayError, ProxyGateway


class Response(io.BytesIO):
    def __init__(self, value=None, *, content_type="application/json", body=None, headers=None):
        super().__init__(body if body is not None else json.dumps(value).encode())
        self.headers = Headers()
        self.headers["Content-Type"] = content_type
        for key, header in (headers or {}).items():
            self.headers[key] = header


def completion(*, content=None, calls=None, prompt=12, answer=5):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return Response({
        "choices": [{"message": message}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": answer},
    })


class GatewayTest(IsolatedAsyncioTestCase):
    async def test_embeddings_order_usage_and_http_errors(self):
        opener = Mock()
        opener.open.side_effect = [
            completion(content="Готово"),
            Response({"data": [
                {"index": 1, "embedding": [2]}, {"index": 0, "embedding": [1]},
            ]}),
            HTTPError("http://proxy.test/v1/chat/completions", 429, "budget", {}, io.BytesIO()),
        ]
        gateway = ProxyGateway(
            "http://proxy.test/v1/", "assistant", embedding_model="vectors", key="gateway-key",
        )
        with patch("mini_agent.http.build_opener", return_value=opener):
            reply = await gateway.complete([Message("user", "Проверь")], [])
            self.assertEqual((reply.input_tokens, reply.output_tokens), (12, 5))
            self.assertEqual(await gateway.embed(["a", "b"]), [[1.0], [2.0]])
            with self.assertRaisesRegex(GatewayError, "HTTP 429"):
                await gateway.complete([Message("user", "Проверь")], [])
        chat_request = opener.open.call_args_list[0].args[0]
        embed_request = opener.open.call_args_list[1].args[0]
        self.assertEqual(chat_request.full_url, "http://proxy.test/v1/chat/completions")
        self.assertEqual(embed_request.full_url, "http://proxy.test/v1/embeddings")
        self.assertEqual(chat_request.get_header("Authorization"), "Bearer gateway-key")
        self.assertNotIn("tools", json.loads(chat_request.data))


    async def test_budget_error_is_explained_without_echoing_provider_details(self):
        opener = Mock()
        details = io.BytesIO(json.dumps({
            "error": {"message": "Budget has been exceeded for secret-key", "type": "auth_error"}
        }).encode())
        opener.open.side_effect = HTTPError(
            "http://proxy.test/v1/chat/completions", 422, "budget", {}, details
        )
        gateway = ProxyGateway("http://proxy.test/v1", "assistant")
        with (
            patch("mini_agent.http.build_opener", return_value=opener),
            self.assertRaisesRegex(GatewayError, "исчерпан бюджет виртуального ключа") as caught,
        ):
            await gateway.complete([Message("user", "Проверь")], [])
        self.assertNotIn("secret-key", str(caught.exception))


class SettingsTest(TestCase):
    def test_dotenv_supplies_settings_without_exporting_secrets(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "test.toml"
            env = root / "agent.env"
            config.write_text(
                '[gateway]\nembedding_model = "assistant-embedding"\n'
                '[integrations]\nexternal_calendar_url = "https://example.test/timetable.ics"\n',
                encoding="utf-8",
            )
            env.write_text(
                "MINI_AGENT_GATEWAY_URL=http://gateway.test/v1\n"
                "MINI_AGENT_GATEWAY_KEY=key-from-file\n"
                "MINI_AGENT_EMBEDDING_MODEL=\nMINI_AGENT_EXTERNAL_CALENDAR_URL=\n"
                "PROVIDER_API_KEY=provider-only-secret\n",
                encoding="utf-8-sig",
            )
            terminal = {"MINI_AGENT_GATEWAY_KEY": "key-from-terminal"}
            with patch.dict(os.environ, terminal, clear=True):
                settings = load_settings(config, env_file=env)
                self.assertEqual(settings.gateway.base_url, "http://gateway.test/v1")
                self.assertEqual(settings.gateway.key, "key-from-terminal")
                self.assertEqual(settings.gateway.embedding_model, "assistant-embedding")
                self.assertEqual(
                    settings.integrations.external_calendar_url, "https://example.test/timetable.ics"
                )
                self.assertNotIn("PROVIDER_API_KEY", os.environ)
                self.assertNotIn("key-from-terminal", repr(settings))


class CliProtocolTest(TestCase):
    def test_chat_uses_gateway_and_mcp_over_streamable_http(self):
        methods = []
        model_requests = []

        def respond(request, *, timeout):
            self.assertGreater(timeout, 0)
            headers = {key.lower(): value for key, value in request.header_items()}
            if request.full_url == "http://gateway.test/v1/chat/completions":
                self.assertEqual(headers["authorization"], "Bearer proxy-key")
                body = json.loads(request.data)
                model_requests.append(body)
                names = {tool["function"]["name"] for tool in body["tools"]}
                self.assertIn("demo__get_date", names)
                self.assertNotIn("demo__unselected", names)
                if len(model_requests) == 1:
                    return completion(calls=[{
                        "id": "call-uuid", "type": "function",
                        "function": {"name": "demo__get_date", "arguments": '{"name":"lab"}'},
                    }])
                if len(model_requests) == 2:
                    last = body["messages"][-1]
                    self.assertEqual(last["tool_call_id"], "call-uuid")
                    tool_result = json.loads(last["content"])
                    self.assertEqual(tool_result["content"][0]["text"], "2026-12-05")
                    return completion(content="Дата 2026-12-05")
                self.assertIn("Дата 2026-12-05", [msg["content"] for msg in body["messages"]])
                return completion(content="Дата сохранена в беседе")

            self.assertEqual(request.full_url, "http://mcp.test/mcp")
            self.assertEqual(headers["authorization"], "Bearer mcp-key")
            if request.get_method() == "DELETE":
                self.assertEqual(headers["mcp-session-id"], "session-id")
                methods.append("DELETE")
                return Response(body=b"")
            body = json.loads(request.data)
            method = body["method"]
            methods.append(method)
            if method == "initialize":
                self.assertNotIn("mcp-session-id", headers)
                self.assertEqual(body["params"]["protocolVersion"], "2025-11-25")
                return Response({
                    "jsonrpc": "2.0", "id": body["id"],
                    "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}},
                }, headers={"Mcp-Session-Id": "session-id"})
            self.assertEqual(headers["mcp-session-id"], "session-id")
            self.assertEqual(headers["mcp-protocol-version"], "2025-06-18")
            if method == "notifications/initialized":
                self.assertNotIn("id", body)
                return Response(body=b"")
            if method == "tools/list":
                if not body["params"]:
                    result = {"tools": [
                        {"name": "unselected", "inputSchema": {"type": "object"}},
                    ], "nextCursor": "next"}
                else:
                    self.assertEqual(body["params"], {"cursor": "next"})
                    result = {"tools": [{
                        "name": "get_date", "description": "Дата демонстрации",
                        "inputSchema": {
                            "type": "object", "properties": {"name": {"type": "string"}},
                        },
                    }]}
                return Response({"jsonrpc": "2.0", "id": body["id"], "result": result})
            self.assertEqual(method, "tools/call")
            self.assertEqual(body["params"], {"name": "get_date", "arguments": {"name": "lab"}})
            result = {
                "jsonrpc": "2.0", "id": body["id"],
                "result": {"content": [{"type": "text", "text": "2026-12-05"}]},
            }
            event = f"id: cursor\ndata:\n\n: heartbeat\n\ndata: {json.dumps(result)}\n\n".encode()
            return Response(content_type="text/event-stream", body=event)

        opener = Mock()
        opener.open.side_effect = respond
        output = io.StringIO()
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            config = workspace / "test.toml"
            config.write_text(
                f'database = {json.dumps(str(workspace / "test.sqlite3"))}\n'
                '[gateway]\nbase_url = "http://gateway.test/v1"\n'
                '[[mcp]]\nname = "demo"\nurl = "http://mcp.test/mcp"\n'
                'token_env = "DEMO_TOKEN"\ntools = ["get_date"]\n',
                encoding="utf-8",
            )
            with (
                patch.dict(
                    os.environ, {"MINI_AGENT_GATEWAY_KEY": "proxy-key", "DEMO_TOKEN": "mcp-key"},
                    clear=True,
                ),
                patch("mini_agent.http.build_opener", return_value=opener),
                patch("builtins.input", side_effect=["Какая дата?", "Повтори дату", "/exit"]),
                redirect_stdout(output),
            ):
                flags = ["--config", str(config), "--workspace", temporary, "chat"]
                self.assertEqual(main(flags), 0)
        self.assertIn("Mini-Agent> Дата 2026-12-05", output.getvalue())
        self.assertIn("Mini-Agent> Дата сохранена в беседе", output.getvalue())
        self.assertEqual(methods, [
            "initialize", "notifications/initialized", "tools/list", "tools/list", "tools/call",
            "DELETE",
        ])

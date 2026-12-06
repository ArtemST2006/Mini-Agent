import asyncio
import base64
import csv
import json
from codecs import BOM_UTF8
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from mini_agent.agent.context import SUMMARY_PREFIX, ContextManager, estimate_input
from mini_agent.agent.instructions import InstructionLoader
from mini_agent.agent.loop import Agent
from mini_agent.agent.skills import SkillCatalog
from mini_agent.agent.tools.filesystem import WorkspaceFiles
from mini_agent.agent.tools.registry import ToolRegistry
from mini_agent.agent.tools.shell import ShellTool
from mini_agent.agent.tools.workspace import WorkspaceTools
from mini_agent.contracts import CommandResult, Message, ModelReply, Task, ToolCall
from mini_agent.execution.sandbox import DockerSandbox
from mini_agent.session.history import InMemoryConversationStore


class WorkspaceTest(TestCase):
    def test_scoped_guides_tree_and_atomic_edit(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "a").mkdir()
            (root / "b").mkdir()
            (root / "AGENTS.md").write_text("Правило корня", encoding="utf-8")
            (root / "a/AGENTS.md").write_text("Правило a", encoding="utf-8")
            (root / "b/AGENTS.md").write_text("Правило b", encoding="utf-8")
            files = WorkspaceFiles(root)
            path = Path("a/date.txt")
            guides = InstructionLoader().load_for(root, path)
            self.assertLess(guides.index("Правило корня"), guides.index("Правило a"))
            self.assertNotIn("Правило b", guides)
            files.write_text(path, "Дата: 5 декабря\r\n")
            files.edit_text(path, "5 декабря", "2026-12-05")
            self.assertEqual(files.read_text(path), "Дата: 2026-12-05\r\n")
            tree = files.tree(Path("."), depth=2)
            children = {entry.name: entry for entry in tree.children}
            self.assertEqual([entry.name for entry in children["a"].children], [
                "AGENTS.md", "date.txt",
            ])
            self.assertTrue(files.tree(Path("a"), depth=0).truncated)
            with self.assertRaises(ValueError):
                files.write_text(Path("../outside.txt"), "out")
            with self.assertRaises(ValueError):
                files.edit_text(path, "нет такого фрагмента", "ошибка")
            self.assertEqual(files.read_text(path), "Дата: 2026-12-05\r\n")

    def test_edit_preserves_windows_utf8_bom_and_crlf(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "example.txt"
            path.write_bytes(BOM_UTF8 + "До правки\r\n".encode())
            WorkspaceFiles(root).edit_text(path, "До правки", "После правки")
            self.assertEqual(path.read_bytes(), BOM_UTF8 + "После правки\r\n".encode())

    def test_link_cannot_leave_workspace(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            secret = root / "other.txt"
            secret.write_text("outside", encoding="utf-8")
            try:
                (workspace / "link.txt").symlink_to(secret)
            except OSError:
                self.skipTest("Символические ссылки недоступны на этом хосте")
            files = WorkspaceFiles(workspace)
            with self.assertRaises(ValueError):
                files.read_text(Path("link.txt"))
            with self.assertRaises(ValueError):
                files.write_text(Path("link.txt"), "modified")
            self.assertEqual(files.tree(Path(".")).children, ())
            self.assertEqual(secret.read_text(encoding="utf-8"), "outside")

    def test_yaml_skill_discovery_and_lazy_loading(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "my-skill"
            skill.mkdir()
            invalid = root / "invalid"
            invalid.mkdir()
            (invalid / "SKILL.md").write_text("---\nname: different\n---\n", encoding="utf-8")
            (skill / "SKILL.md").write_text(
                "---\nname: my-skill\ndescription: >-\n  Две строки\n  описания\n"
                "metadata:\n  owner: team\n---\n# Полная инструкция\n",
                encoding="utf-8",
            )
            catalog = SkillCatalog()
            (info,) = catalog.discover(root)
            self.assertEqual(info.name, "my-skill")
            self.assertEqual(info.description, "Две строки описания")
            self.assertEqual(catalog.load(info), "# Полная инструкция")


class AgentTest(IsolatedAsyncioTestCase):
    async def test_native_round_trips_apply_file_changes_and_keep_session(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "nested").mkdir()
            (root / "nested/AGENTS.md").write_text("Пиши ISO-дату", encoding="utf-8")
            (root / "nested/date.txt").write_text("5 декабря", encoding="utf-8")
            registry = ToolRegistry()
            workspace = WorkspaceTools(root)
            workspace.register(registry)
            calls = (
                ToolCall("guide", "read_instructions", {"path": "nested/date.txt"}),
                ToolCall("file", "read_file", {"path": "nested/date.txt"}),
            )
            edit = ToolCall("edit", "edit_file", {
                "path": "nested/date.txt", "old": "5 декабря", "new": "2026-12-05",
            })
            gateway = AsyncMock()
            gateway.complete.side_effect = [
                ModelReply(Message("assistant", tool_calls=calls)),
                ModelReply(Message("assistant", tool_calls=(edit,))),
                ModelReply(Message("assistant", "Исправлено")),
                ModelReply(Message("assistant", "2026-12-05")),
            ]
            store = InMemoryConversationStore()
            agent = Agent(
                gateway, store, ContextManager(gateway), registry,
                system_prompt=workspace.system_prompt,
            )
            self.assertEqual(await agent.run(Task("1", "s", "cli", "Исправь дату")), "Исправлено")
            self.assertEqual(await agent.run(Task("2", "s", "cli", "Какая дата?")), "2026-12-05")
            self.assertEqual((root / "nested/date.txt").read_text(encoding="utf-8"), "2026-12-05")
            requests = gateway.complete.await_args_list
            sent, definitions = requests[0].args
            self.assertIn("Исправь дату", sent[-1].content)
            self.assertIn("edit_file", {tool.name for tool in definitions})
            results = requests[1].args[0][-2:]
            self.assertEqual([message.tool_call_id for message in results], ["guide", "file"])
            self.assertIn("Пиши ISO-дату", results[0].content)
            self.assertIn("Исправлено", [message.content for message in requests[3].args[0]])

    async def test_tool_error_returns_to_model_and_step_limit_disables_tools(self):
        with TemporaryDirectory() as temporary:
            workspace = WorkspaceTools(Path(temporary))
            tools = ToolRegistry()
            workspace.register(tools)
            gateway = AsyncMock()
            gateway.complete.side_effect = [
                ModelReply(Message("assistant", tool_calls=(ToolCall("bad", "read_file", {}),))),
                ModelReply(Message("assistant", "Нужен путь")),
            ]
            agent = Agent(
                gateway, InMemoryConversationStore(), ContextManager(gateway), tools, max_steps=1,
            )
            self.assertEqual(await agent.run(Task("1", "s", "cli", "Прочитай файл")), "Нужен путь")
            messages, specs = gateway.complete.await_args.args
            self.assertEqual(specs, [])
            self.assertEqual(messages[-1].tool_call_id, "bad")
            self.assertIn("path", json.loads(messages[-1].content)["error"])

    async def test_compaction_fits_window_preserving_complete_tool_round(self):
        gateway = AsyncMock()
        gateway.complete.return_value = ModelReply(Message("assistant", "Ранее обсуждали даты."))
        context = ContextManager(gateway, context_budget=2_400, reply_tokens=300)
        system = Message("system", "Правила проекта")
        recent = [
            Message("user", "Проверь файлы"),
            Message("assistant", tool_calls=(
                ToolCall("one", "read_file", {"path": "a"}),
                ToolCall("two", "read_file", {"path": "b"}),
            )),
            Message("tool", "2026-12-05", tool_call_id="one"),
            Message("tool", "2026-12-06", tool_call_id="two"),
        ]
        history = [Message("user", "Старое сообщение " * 200), Message("assistant", "Окей")]
        prepared = await context.prepare("test", [*history, *recent], system=system)
        self.assertTrue(prepared[0].content.startswith(SUMMARY_PREFIX))
        self.assertEqual(prepared[1:], recent)
        self.assertLessEqual(estimate_input([system, *prepared]), context.input_budget)
        summary_messages, tools = gateway.complete.await_args.args
        self.assertEqual(tools, ())
        self.assertLessEqual(estimate_input(summary_messages), context.input_budget)


    async def test_compaction_shortens_large_tool_output_without_losing_latest_exchange(self):
        gateway = AsyncMock()
        gateway.complete.return_value = ModelReply(Message("assistant", "Краткая сводка"))
        context = ContextManager(gateway, context_budget=2_400, reply_tokens=300)
        execute = Message("assistant", tool_calls=(
            ToolCall("command", "shell", {"command": "pwd", "shell": "bash"}),
            ToolCall("file", "read_file", {"path": "example.txt"}),
        ))
        turn = [
            Message("user", "Прочитай файл и проверь путь"),
            execute,
            Message("tool", "/workspace\n" + ("Результат " * 1_000), tool_call_id="command"),
            Message("tool", "Правило проекта\n" + ("Фрагмент " * 2_000), tool_call_id="file"),
        ]
        prepared = await context.prepare("test", [
            Message("user", "Старый вопрос " * 300),
            Message("assistant", "Старый ответ"),
            *turn,
        ])
        self.assertEqual(prepared[-3], execute)
        self.assertEqual([msg.tool_call_id for msg in prepared[-2:]], ["command", "file"])
        self.assertTrue(prepared[-2].content.startswith("/workspace"))
        self.assertTrue(prepared[-1].content.startswith("Правило проекта"))
        self.assertLessEqual(estimate_input(prepared), context.input_budget)


class ShellTest(IsolatedAsyncioTestCase):
    async def test_shell_delegates_to_sandbox(self):
        sandbox = AsyncMock()
        sandbox.run.return_value = CommandResult(0, "ок\n", "")
        result = await ShellTool(sandbox).execute({"shell": "pwsh", "command": "Get-Location"})
        sandbox.run.assert_awaited_once_with("Get-Location", "pwsh")
        self.assertEqual(json.loads(result)["stdout"], "ок\n")

    async def test_docker_arguments_and_bounded_output(self):
        with TemporaryDirectory(prefix="mini-agent, ") as temporary:
            root = Path(temporary).resolve()
            sandbox = DockerSandbox(root, windows_image="example:windows", max_output=5)
            linux = sandbox._create_args("test-linux", "pwd", "bash")
            self.assertIn("--network=none", linux)
            self.assertEqual(linux[-2:], ["-c", "pwd"])
            mount = next(csv.reader([linux[linux.index("--mount") + 1]]))
            self.assertIn(f"source={root}", mount)
            self.assertIn("readonly", mount)
            windows = sandbox._create_args("test-windows", "Get-Location", "pwsh")
            self.assertIn("--isolation=hyperv", windows)
            script = base64.b64decode(windows[-1]).decode("utf-16-le")
            self.assertIn("PSVersion.Major -lt 7", script)
            self.assertTrue(script.endswith("Get-Location"))

            def finished_process(output):
                process = AsyncMock()
                process.stdout = asyncio.StreamReader()
                process.stdout.feed_data(output)
                process.stdout.feed_eof()
                process.stderr = asyncio.StreamReader()
                process.stderr.feed_eof()
                process.wait.return_value = 0
                return process

            with (
                patch("asyncio.create_subprocess_exec", side_effect=[
                    finished_process(b"container-id\n"), finished_process(b"123456789")
                ]) as start,
                patch.object(sandbox, "_remove", new_callable=AsyncMock) as remove,
            ):
                result = await sandbox.run("pwd", "bash")
            create, attach = [call.args for call in start.await_args_list]
            self.assertEqual(create[:2], ("docker", "create"))
            container = create[create.index("--name") + 1]
            self.assertEqual(attach, ("docker", "start", "--attach", container))
            remove.assert_awaited_once_with(container)
            self.assertEqual(result.exit_code, 0)
            self.assertTrue(result.stdout.startswith("12345\n"))
            self.assertNotIn("6789", result.stdout)

    async def test_timeout_removes_created_container(self):
        with TemporaryDirectory() as temporary:
            sandbox = DockerSandbox(Path(temporary), timeout=0.01)
            processes = [AsyncMock(), AsyncMock()]
            for process in processes:
                process.stdout = asyncio.StreamReader()
                process.stdout.feed_eof()
                process.stderr = asyncio.StreamReader()
                process.stderr.feed_eof()
                process.returncode = None
            processes[0].wait.return_value = 0
            killed = asyncio.Event()
            processes[1].kill = killed.set

            async def wait_for_kill():
                await killed.wait()
                return 137

            processes[1].wait.side_effect = wait_for_kill
            with (
                patch("asyncio.create_subprocess_exec", side_effect=processes),
                patch.object(sandbox, "_remove", new_callable=AsyncMock) as remove,
            ):
                result = await sandbox.run("sleep 20")
            self.assertEqual(result.exit_code, 124)
            self.assertTrue(killed.is_set())
            remove.assert_awaited_once()

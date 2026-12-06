import asyncio
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from mini_agent.agent.memory import VectorMemory
from mini_agent.app import build_harness
from mini_agent.bus.queue import PersistentTaskQueue
from mini_agent.channels.telegram import TelegramChannel
from mini_agent.cli.entry import _answer
from mini_agent.config.schema import GatewaySettings, Settings
from mini_agent.contracts import Message, TaskResult
from mini_agent.gateway.client import ProxyGateway
from mini_agent.observability.logging import configure_logging
from mini_agent.observability.tracing import configure_tracing
from mini_agent.observability.usage import UsageStore
from mini_agent.session.history import ConversationRepository


class HarnessTest(IsolatedAsyncioTestCase):
    async def test_queue_claim_is_atomic_and_orders_tasks_by_session(self):
        with TemporaryDirectory() as temporary:
            db = Path(temporary) / "harness.sqlite3"
            first, second = PersistentTaskQueue(db), PersistentTaskQueue(db)
            a = await first.enqueue("shared", "telegram", "Первый")
            b = await second.enqueue("shared", "cli", "Второй")
            c = await second.enqueue("another", "cli", "Независимый")
            tasks = await asyncio.gather(first.claim(), second.claim())
            self.assertCountEqual(tasks, [a, c])
            self.assertIsNone(await first.claim())
            await second.finish(TaskResult(a.id, "done", "Ответ"))
            self.assertEqual(await first.claim(), b)

    async def test_worker_does_not_repeat_interrupted_actions(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            settings = Settings(workspace=workspace, database=str(workspace / "test.sqlite3"))
            queue = PersistentTaskQueue(settings.database)
            old = await queue.enqueue("local", "cli", "Изменить файл")
            self.assertEqual(await queue.claim(), old)
            waiting = await queue.enqueue("local", "cli", "Продолжить")

            async with build_harness(settings) as app:
                app.worker.agent.run = AsyncMock(return_value="Готово")
                self.assertTrue(await app.worker.run_once())
                app.worker.agent.run.assert_awaited_once_with(waiting)

            self.assertEqual((await queue.get_result(old.id)).state, "failed")
            self.assertEqual(
                await queue.get_result(waiting.id), TaskResult(waiting.id, "done", "Готово")
            )

    async def test_same_worker_never_recovers_its_own_active_task(self):
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            settings = Settings(workspace=workspace, database=str(workspace / "test.sqlite3"))
            entered = asyncio.Event()
            release = asyncio.Event()

            async def answer(task):
                entered.set()
                await release.wait()
                return task.text

            async with build_harness(settings) as app:
                app.worker.agent.run = AsyncMock(side_effect=answer)
                first = await app.queue.enqueue("local", "cli", "Первый запрос")
                second = await app.queue.enqueue("local", "telegram", "Второй запрос")
                running = asyncio.create_task(app.worker.run_once())
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    self.assertFalse(await app.worker.run_once())
                    self.assertEqual((await app.queue.get_result(first.id)).state, "running")
                    self.assertEqual((await app.queue.get_result(second.id)).state, "queued")
                finally:
                    release.set()
                    await running
                self.assertTrue(await app.worker.run_once())
                self.assertEqual((await app.queue.get_result(first.id)).text, first.text)
                self.assertEqual((await app.queue.get_result(second.id)).text, second.text)

    async def test_cli_and_telegram_share_history_memory_and_usage_after_restart(self):
        def gateway(_self, path, body):
            if path == "/embeddings":
                self.assertEqual(body["model"], "vectors")
                data = {
                    "data": [{"index": 0, "embedding": [0.1, 0.9]}],
                    "usage": {"prompt_tokens": 6, "total_tokens": 6},
                }
                return data, "embedding-call", Decimal("0.001")
            self.assertEqual(path, "/chat/completions")
            messages = body["messages"]
            if messages[-1]["content"] == "Кодовое слово — март":
                answer = "Кодовое слово принято."
            else:
                self.assertIn("Кодовое слово — март", [message["content"] for message in messages])
                self.assertIn("чёрный чай", messages[0]["content"])
                answer = "Март, чёрный чай."
            return (
                {
                    "choices": [{"message": {"role": "assistant", "content": answer}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 4},
                },
                "chat-call",
                Decimal("0.002"),
            )

        def update(update_id, text, owner=42):
            return {
                "update_id": update_id,
                "message": {
                    "from": {"id": owner},
                    "chat": {"type": "private", "id": owner},
                    "text": text,
                },
            }

        with TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            settings = Settings(
                workspace=workspace,
                database=str(workspace / "db.sqlite3"),
                gateway=GatewaySettings(embedding_model="vectors"),
            )
            logs, output = io.StringIO(), io.StringIO()
            with (
                patch.object(ProxyGateway, "_http", gateway),
                redirect_stderr(logs),
                configure_logging(),
                configure_tracing(""),
                redirect_stdout(output),
            ):
                async with build_harness(settings) as app:
                    bot = TelegramChannel(
                        app.queue, token="123:test", owner_id=42, session_id="local"
                    )
                    bot._api = AsyncMock()
                    await bot._accept(update(1, "/start"))
                    self.assertIn("Mini-Agent", bot._api.await_args.args[1]["text"])
                    await bot._accept(update(2, "От другого пользователя", owner=43))
                    await bot._accept(update(3, "Кодовое слово — март"))
                    await bot._accept(update(3, "Кодовое слово — март"))
                    self.assertTrue(await app.worker.run_once())
                    item = await app.queue.next_delivery(bot.delivery_key)
                    self.assertEqual(item.text, "Кодовое слово принято.")
                    await app.queue.mark_delivered(item.task_id, bot.delivery_key)
                    self.assertIsNone(await app.queue.next_delivery(bot.delivery_key))
                    self.assertFalse(await app.worker.run_once())
                    self.assertTrue(
                        await _answer(app, "/remember Я предпочитаю чёрный чай", "local")
                    )

                async with build_harness(settings) as app:
                    self.assertTrue(await _answer(app, "Вспомни память и кодовое слово", "local"))
                    self.assertTrue(await _answer(app, "/recall Какой напиток я люблю?", "new"))

            self.assertIn("Mini-Agent> Март, чёрный чай.", output.getvalue())
            self.assertIn("• Я предпочитаю чёрный чай", output.getvalue())
            records = [json.loads(line) for line in logs.getvalue().splitlines()]
            gateway_events = [record for record in records if record["event"] == "gateway.usage"]
            self.assertEqual(len(gateway_events), 5)
            self.assertTrue(
                all(record["trace_id"] and record["task_id"] for record in gateway_events)
            )
            self.assertNotIn("чёрный чай", logs.getvalue())
            report = UsageStore(settings.database).report()
            self.assertIn("assistant | 2 | 20 | 8 | $0.004 (2/2)", report)
            self.assertIn("vectors | 3 | 18 | — | $0.003 (3/3)", report)
            self.assertIn("embedding-call", report)

    async def test_vector_search_ranks_semantic_matches(self):
        class Gateway:
            async def embed(self, texts):
                embeddings = {
                    "Я предпочитаю чёрный чай": [0.1, 0.9],
                    "Любимая IDE — PyCharm": [1.0, 0.0],
                    "Какой напиток я люблю?": [0.0, 1.0],
                }
                return [embeddings[text] for text in texts]

        with TemporaryDirectory() as temporary:
            db = Path(temporary) / "memory.sqlite3"
            memory = VectorMemory(Gateway(), db, model="vectors")
            await memory.remember("Любимая IDE — PyCharm")
            fact_id = await memory.remember("Я предпочитаю чёрный чай")
            self.assertEqual(await memory.remember("Я предпочитаю чёрный чай"), fact_id)
            reopened = VectorMemory(Gateway(), db, model="vectors")
            hits = await reopened.search("Какой напиток я люблю?")
            self.assertEqual([hit.id for hit in hits], [fact_id])
            self.assertGreater(hits[0].score, 0.99)
            self.assertEqual(
                await VectorMemory(Gateway(), db, model="other").search("Какой напиток я люблю?"),
                [],
            )

    async def test_old_history_and_parallel_appends_survive(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "old.sqlite3"
            previous = ConversationRepository(path)
            await previous.save_context("local", [Message("user", "Старая история")])
            new = ConversationRepository(path)
            await asyncio.gather(
                *(new.append("local", Message("assistant", str(index))) for index in range(10))
            )
            messages = await new.load("local")
            self.assertEqual(messages[0], Message("user", "Старая история"))
            self.assertCountEqual([row.content for row in messages[1:]], map(str, range(10)))

"""Постоянная очередь запросов и ответов для всех каналов."""

import asyncio
from pathlib import Path
from uuid import uuid4

from mini_agent.contracts import Task, TaskResult
from mini_agent.session.database import connect

TERMINAL_STATES = ("done", "failed")


class PersistentTaskQueue:
    def __init__(self, database: str | Path) -> None:
        self.database = Path(database).resolve()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.database) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    position INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    session_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    input TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued'
                        CHECK (state IN ('queued', 'running', 'done', 'failed')),
                    result TEXT,
                    delivery_key TEXT,
                    delivered INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS tasks_state_position ON tasks(state, position);
                CREATE UNIQUE INDEX IF NOT EXISTS tasks_running_session
                    ON tasks(session_id) WHERE state = 'running';
                CREATE INDEX IF NOT EXISTS tasks_pending_delivery
                    ON tasks(delivery_key, position) WHERE delivered = 0;
            """)

    async def enqueue(
        self,
        session_id: str,
        channel: str,
        text: str,
        *,
        task_id: str | None = None,
        delivery_key: str | None = None,
    ) -> Task:
        if not session_id.strip() or not text.strip():
            raise ValueError("Укажите сессию и текст запроса")
        return await asyncio.to_thread(
            self._enqueue, task_id or uuid4().hex, session_id, channel, text, delivery_key
        )

    def _enqueue(self, task_id, session_id, channel, text, delivery_key) -> Task:
        with connect(self.database) as connection:
            connection.execute(
                """
                INSERT INTO tasks(id, session_id, channel, input, delivery_key)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
                """,
                (task_id, session_id, channel, text, delivery_key),
            )
            row = connection.execute(
                "SELECT id, session_id, channel, input FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            return Task(*row)

    async def claim(self) -> Task | None:
        return await asyncio.to_thread(self._claim)

    def _claim(self) -> Task | None:
        with connect(self.database) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""
                SELECT pending.id, pending.session_id, pending.channel, pending.input
                FROM tasks AS pending
                WHERE pending.state = 'queued' AND NOT EXISTS (
                    SELECT 1 FROM tasks AS active
                    WHERE active.state = 'running' AND active.session_id = pending.session_id
                )
                ORDER BY pending.position LIMIT 1
            """).fetchone()
            if row is None:
                return None
            connection.execute("UPDATE tasks SET state = 'running' WHERE id = ?", (row[0],))
            return Task(*row)

    async def finish(self, result: TaskResult) -> None:
        if result.state not in TERMINAL_STATES:
            raise ValueError("Задачу можно завершить только с итоговым статусом")
        await asyncio.to_thread(self._finish, result)

    def _finish(self, result: TaskResult) -> None:
        with connect(self.database) as connection:
            changed = connection.execute(
                "UPDATE tasks SET state = ?, result = ? WHERE id = ? AND state = 'running'",
                (result.state, result.text, result.task_id),
            ).rowcount
            if changed != 1:
                raise RuntimeError("У задачи нет активного выполнения")

    async def recover_interrupted(self) -> int:
        """Вызывать под блокировкой worker, когда предыдущий worker уже завершился."""
        return await asyncio.to_thread(self._recover_interrupted)

    def _recover_interrupted(self) -> int:
        with connect(self.database) as connection:
            return connection.execute(
                "UPDATE tasks SET state = 'failed', result = ? WHERE state = 'running'",
                ("Выполнение прервалось. Проверьте результат инструментов перед повтором.",),
            ).rowcount

    async def get_result(self, task_id: str) -> TaskResult | None:
        return await asyncio.to_thread(self._get_result, task_id)

    def _get_result(self, task_id: str) -> TaskResult | None:
        with connect(self.database) as connection:
            row = connection.execute(
                "SELECT id, state, result FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            return TaskResult(*row) if row else None

    async def next_delivery(self, delivery_key: str) -> TaskResult | None:
        return await asyncio.to_thread(self._next_delivery, delivery_key)

    def _next_delivery(self, delivery_key: str) -> TaskResult | None:
        with connect(self.database) as connection:
            row = connection.execute(
                """
                SELECT id, state, result FROM tasks
                WHERE delivery_key = ? AND delivered = 0 AND state IN ('done', 'failed')
                ORDER BY position LIMIT 1
                """,
                (delivery_key,),
            ).fetchone()
            return TaskResult(*row) if row else None

    async def mark_delivered(self, task_id: str, delivery_key: str) -> None:
        await asyncio.to_thread(self._mark_delivered, task_id, delivery_key)

    def _mark_delivered(self, task_id: str, delivery_key: str) -> None:
        with connect(self.database) as connection:
            connection.execute(
                "UPDATE tasks SET delivered = 1 WHERE id = ? AND delivery_key = ?",
                (task_id, delivery_key),
            )

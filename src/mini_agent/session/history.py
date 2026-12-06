import asyncio
import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from mini_agent.contracts import Message, ToolCall
from mini_agent.session.database import connect

INSERT_MESSAGE = """
    INSERT INTO messages (session_id, seq, role, content, tool_calls, tool_call_id)
    VALUES (?, ?, ?, ?, ?, ?)
"""


class ConversationRepository:
    """Постоянное хранилище сессий в SQLite."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.db_path) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS messages (
                    session_id TEXT,
                    seq INTEGER,
                    role TEXT,
                    content TEXT,
                    tool_calls TEXT,
                    tool_call_id TEXT,
                    PRIMARY KEY (session_id, seq)
                );
                CREATE TABLE IF NOT EXISTS context_summary (
                    session_id TEXT PRIMARY KEY,
                    summary TEXT
                );
            """)

    async def load(self, session_id: str) -> Sequence[Message]:
        return await asyncio.to_thread(self._load, session_id)

    def _load(self, session_id: str) -> Sequence[Message]:
        with connect(self.db_path) as connection:
            connection.execute("BEGIN")
            summary = connection.execute(
                "SELECT summary FROM context_summary WHERE session_id = ?", (session_id,)
            ).fetchone()
            rows = connection.execute(
                """
                SELECT role, content, tool_calls, tool_call_id FROM messages
                WHERE session_id = ? ORDER BY seq
                """,
                (session_id,),
            )
            # Старые базы могли хранить сводку отдельно.
            messages = [Message("system", summary[0])] if summary and summary[0] else []
            messages.extend(
                Message(
                    role,
                    content,
                    tuple(ToolCall(**call) for call in json.loads(calls)) if calls else (),
                    call_id,
                )
                for role, content, calls, call_id in rows
            )
            return messages

    async def append(self, session_id: str, message: Message) -> None:
        await asyncio.to_thread(self._append, session_id, message)

    def _append(self, session_id: str, message: Message) -> None:
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            seq = connection.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            connection.execute(INSERT_MESSAGE, (session_id, seq, *_message_values(message)))

    async def save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        await asyncio.to_thread(self._save_context, session_id, tuple(messages))

    def _save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        with connect(self.db_path) as connection:
            connection.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            connection.execute("DELETE FROM context_summary WHERE session_id = ?", (session_id,))
            connection.executemany(
                INSERT_MESSAGE,
                (
                    (session_id, seq, *_message_values(message))
                    for seq, message in enumerate(messages, start=1)
                ),
            )


def _message_values(message: Message) -> tuple:
    calls = (
        json.dumps([asdict(call) for call in message.tool_calls]) if message.tool_calls else None
    )
    return message.role, message.content, calls, message.tool_call_id


class InMemoryConversationStore:
    """Контекст на время жизни процесса."""

    def __init__(self) -> None:
        self._sessions: dict[str, tuple[Message, ...]] = {}

    async def load(self, session_id: str) -> Sequence[Message]:
        return self._sessions.get(session_id, ())

    async def append(self, session_id: str, message: Message) -> None:
        history = self._sessions.get(session_id, ())
        self._sessions[session_id] = (*history, message)

    async def save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        self._sessions[session_id] = tuple(messages)

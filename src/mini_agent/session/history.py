import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from mini_agent.contracts import Message, ToolCall


class ConversationRepository:
    """Постоянное хранилище сессий в SQLite."""

    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    session_id TEXT,
                    seq INTEGER,
                    role TEXT,
                    content TEXT,
                    tool_calls TEXT,
                    tool_call_id TEXT,
                    PRIMARY KEY (session_id, seq)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS context_summary (
                    session_id TEXT PRIMARY KEY,
                    summary TEXT
                )
            """)
            conn.commit()

    def _row_to_message(self, row: tuple) -> Message:
        role, content, tool_calls_json, tool_call_id = row
        tool_calls = ()
        if tool_calls_json:
            calls_data = json.loads(tool_calls_json)
            tool_calls = tuple(
                ToolCall(id=c["id"], name=c["name"], arguments=c["arguments"])
                for c in calls_data
            )
        return Message(role=role, content=content, tool_calls=tool_calls, tool_call_id=tool_call_id)

    async def load(self, session_id: str) -> Sequence[Message]:
        def _load() -> Sequence[Message]:
            with sqlite3.connect(self.db_path) as conn:
                # Загружаем сводку, если она есть (для компакции)
                cursor = conn.execute(
                    "SELECT summary FROM context_summary WHERE session_id = ?", (session_id,)
                )
                summary_row = cursor.fetchone()
                
                # Загружаем сами сообщения
                cursor = conn.execute(
                    "SELECT role, content, tool_calls, tool_call_id FROM messages "
                    "WHERE session_id = ? ORDER BY seq",
                    (session_id,),
                )
                messages = [self._row_to_message(row) for row in cursor.fetchall()]
                
                # Если есть сводка, вставляем её в начало как system message
                if summary_row and summary_row[0]:
                    summary_msg = Message(role="system", content=summary_row[0])
                    return [summary_msg, *messages]
                return messages

        import asyncio
        return await asyncio.to_thread(_load)

    async def append(self, session_id: str, message: Message) -> None:
        def _append() -> None:
            with sqlite3.connect(self.db_path) as conn:
                # Получаем следующий seq
                cursor = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE session_id = ?",
                    (session_id,),
                )
                seq = cursor.fetchone()[0]
                
                tool_calls_json = None
                if message.tool_calls:
                    tool_calls_json = json.dumps([
                        {"id": c.id, "name": c.name, "arguments": c.arguments}
                        for c in message.tool_calls
                    ])
                
                conn.execute(
                    "INSERT INTO messages (session_id, seq, role, content, tool_calls, tool_call_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (session_id, seq, message.role, message.content, tool_calls_json, message.tool_call_id),
                )
                conn.commit()

        import asyncio
        await asyncio.to_thread(_append)

    async def save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        """Полностью перезаписывает контекст (используется после компакции)."""
        def _save() -> None:
            with sqlite3.connect(self.db_path) as conn:
                # Удаляем старые сообщения
                conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
                # Удаляем старую сводку
                conn.execute("DELETE FROM context_summary WHERE session_id = ?", (session_id,))
                
                # Сохраняем новые сообщения
                for seq, msg in enumerate(messages, start=1):
                    tool_calls_json = None
                    if msg.tool_calls:
                        tool_calls_json = json.dumps([
                            {"id": c.id, "name": c.name, "arguments": c.arguments}
                            for c in msg.tool_calls
                        ])
                    conn.execute(
                        "INSERT INTO messages (session_id, seq, role, content, tool_calls, tool_call_id) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (session_id, seq, msg.role, msg.content, tool_calls_json, msg.tool_call_id),
                    )
                conn.commit()

        import asyncio
        await asyncio.to_thread(_save)


class InMemoryConversationStore:
    """Контекст локального CLI на время жизни процесса."""
    
    # ... (оставь код без изменений, он рабочий)
    def __init__(self) -> None:
        self._sessions: dict[str, tuple[Message, ...]] = {}

    async def load(self, session_id: str) -> Sequence[Message]:
        return self._sessions.get(session_id, ())

    async def append(self, session_id: str, message: Message) -> None:
        history = self._sessions.get(session_id, ())
        self._sessions[session_id] = (*history, message)

    async def save_context(self, session_id: str, messages: Sequence[Message]) -> None:
        self._sessions[session_id] = tuple(messages)
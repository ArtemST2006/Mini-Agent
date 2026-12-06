"""Долговременная память владельца в SQLite."""

import asyncio
import heapq
import json
import math
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from mini_agent.contracts import LLMGateway, MemoryHit
from mini_agent.session.database import connect

MAX_FACT_LENGTH = 2_000
MIN_SIMILARITY = 0.35


class VectorMemory:
    def __init__(self, gateway: LLMGateway, database: str | Path, *, model: str) -> None:
        self.gateway = gateway
        self.database = Path(database)
        self.model = model
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.database) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS memory_facts (
                    id TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    text TEXT NOT NULL,
                    vector TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS memory_facts_model ON memory_facts(model);
            """)

    async def remember(self, text: str) -> str:
        text = text.strip()
        if not text or len(text) > MAX_FACT_LENGTH:
            raise ValueError(f"Длина записи памяти должна быть от 1 до {MAX_FACT_LENGTH} символов")
        fact_id = sha256(f"{self.model}\0{text}".encode()).hexdigest()
        if not await asyncio.to_thread(self._exists, fact_id):
            vector = await self._embed(text)
            await asyncio.to_thread(self._save, fact_id, text, vector)
        return fact_id

    async def search(self, query: str, limit: int = 5) -> Sequence[MemoryHit]:
        query = query.strip()
        if not query or limit <= 0 or not await asyncio.to_thread(self._exists):
            return []
        query_vector = await self._embed(query[:4_000])
        return await asyncio.to_thread(self._search, query_vector, limit)

    async def _embed(self, text: str) -> list[float]:
        vectors = await self.gateway.embed([text])
        if len(vectors) != 1:
            raise ValueError("Шлюз не вернул вектор для памяти")
        vector = vectors[0]
        length = math.hypot(*vector)
        if not math.isfinite(length) or length == 0:
            raise ValueError("Шлюз вернул некорректный вектор для памяти")
        return [value / length for value in vector]

    def _exists(self, fact_id: str | None = None) -> bool:
        with connect(self.database) as connection:
            if fact_id is not None:
                return (
                    connection.execute(
                        "SELECT 1 FROM memory_facts WHERE id = ?", (fact_id,)
                    ).fetchone()
                    is not None
                )
            return (
                connection.execute(
                    "SELECT 1 FROM memory_facts WHERE model = ? LIMIT 1", (self.model,)
                ).fetchone()
                is not None
            )

    def _save(self, fact_id: str, text: str, vector: list[float]) -> None:
        with connect(self.database) as connection:
            connection.execute(
                "INSERT INTO memory_facts VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                (fact_id, self.model, text, json.dumps(vector, separators=(",", ":"))),
            )

    def _search(self, query: list[float], limit: int) -> list[MemoryHit]:
        def scored(rows):
            for fact_id, text, raw_vector in rows:
                vector = json.loads(raw_vector)
                if len(vector) == len(query):
                    score = math.fsum(
                        left * right for left, right in zip(query, vector, strict=True)
                    )
                    if score >= MIN_SIMILARITY:
                        yield MemoryHit(fact_id, text, score)

        with connect(self.database) as connection:
            rows = connection.execute(
                "SELECT id, text, vector FROM memory_facts WHERE model = ?", (self.model,)
            )
            return heapq.nlargest(limit, scored(rows), key=lambda hit: hit.score)

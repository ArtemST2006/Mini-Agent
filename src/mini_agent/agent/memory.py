from collections.abc import Sequence

from mini_agent.contracts import LLMGateway, MemoryHit


class VectorMemory:
    def __init__(self, gateway: LLMGateway) -> None:
        self.gateway = gateway

    async def remember(self, text: str) -> str:
        """TODO: постоянное хранилище и embedding через общий LLM-шлюз."""
        raise NotImplementedError("Долговременная память пока не реализована")

    async def search(self, query: str, limit: int = 5) -> Sequence[MemoryHit]:
        raise NotImplementedError("Векторный поиск пока не реализован")

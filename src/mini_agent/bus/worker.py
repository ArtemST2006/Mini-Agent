from mini_agent.agent.loop import Agent
from mini_agent.contracts import TaskQueue


class TaskWorker:
    def __init__(self, queue: TaskQueue, agent: Agent) -> None:
        self.queue = queue
        self.agent = agent

    async def run(self) -> None:
        """TODO: получать задачи, вызывать Agent.run и сохранять итог done или failed."""
        raise NotImplementedError("Обработчик очереди пока не реализован")

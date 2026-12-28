"""Per-problem limit for the non-streaming SWE-Bench Pro V2 chat runner only."""

import threading
from contextlib import contextmanager
from unittest.mock import patch

from sevolo.agent import Agent
from sevolo.providers import ChatProvider


class _Exhausted(Exception):
    pass


class TokenBudget:
    """Count reported input and output once, including concurrent in-flight calls."""

    def __init__(self, limit):
        if type(limit) is not int or limit <= 0:
            raise ValueError("Expected a positive token limit")
        self.limit = limit
        self.used = 0
        self._lock = threading.Lock()

    def exhausted(self):
        with self._lock:
            return self.used >= self.limit

    def charge(self, usage):
        with self._lock:
            self.used += usage["input"] + usage["output"]


@contextmanager
def evaluation_budget(limit=5_000_000):
    """Install after the runner's trace hooks, in a dedicated process per problem.

    All agents in this process use ChatProvider.complete, including summaries
    and history compression. Never hold the accounting lock during a request.
    """
    budget = TokenBudget(limit)
    complete = ChatProvider.complete
    run = Agent._run_task
    dispatch = Agent.dispatch

    def request(provider, *args, **kwargs):
        if budget.exhausted():
            raise _Exhausted
        reply = complete(provider, *args, **kwargs)
        budget.charge(reply["usage"])
        return reply

    def task(agent, *args, **kwargs):
        try:
            return run(agent, *args, **kwargs)
        except _Exhausted:
            agent.limited = True
            agent._join_pending()
            return "评测 Token 预算已达到，任务可能未完成。"

    def tool(agent, call):
        if call["name"] in ("spawn_agent", "swarm") and budget.exhausted():
            return "评测 Token 预算已用完"
        return dispatch(agent, call)

    with (
        patch.object(ChatProvider, "complete", request),
        patch.object(Agent, "_run_task", task),
        patch.object(Agent, "dispatch", tool),
    ):
        yield budget

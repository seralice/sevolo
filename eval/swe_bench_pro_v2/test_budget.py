"""Offline checks for the isolated SWE-Bench chat runner."""

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from eval.swe_bench_pro_v2.budget import evaluation_budget
from sevolo.agent import Agent
from sevolo.providers import ChatProvider, assistant, make_usage


class EvaluationBudgetTests(unittest.TestCase):
    def test_limit_blocks_next_request_and_spawn_only_in_evaluation(self):
        reply = assistant("", [{"name": "spawn_agent", "id": "id", "args": {"task": "probe"}}],
                          make_usage(4_999_999, 1, cache_read=100))
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            ChatProvider, "complete", return_value=reply
        ) as complete:
            a = Agent({"api": "chat", "api_key": "offline", "model": "mock",
                       "base_url": "http://127.0.0.1:1/v1"}, Path(tmp))
            self.addCleanup(a.provider.client.close)
            a.swarm_mode = True
            a.max_steps = 2
            with evaluation_budget() as budget:
                self.assertIn("预算", a.run_task("test"))
                self.assertEqual(budget.used, 5_000_000)
                self.assertTrue(budget.exhausted())
                self.assertTrue(a.limited)
                self.assertFalse(a.subagents.items)
                complete.assert_called_once()
            self.assertIs(ChatProvider.complete, complete)
            with evaluation_budget() as fresh:
                self.assertEqual(fresh.used, 0)

    def test_in_flight_requests_are_all_counted(self):
        ready = threading.Barrier(2, timeout=5)

        def complete(provider):
            ready.wait()
            return assistant("ok", [], make_usage(2, 1))

        with patch.object(ChatProvider, "complete", complete), evaluation_budget(3) as budget:
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(ChatProvider.complete, [object(), object()]))
            self.assertEqual(budget.used, 6)
            self.assertTrue(budget.exhausted())

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sevolo import providers
from sevolo.agent import Agent


class AsyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stub = patch("sevolo.agent.make_provider", side_effect=lambda cfg: Mock())
        stub.start()
        self.addCleanup(stub.stop)
        self.a = Agent({}, self.root)
        self.a.max_steps = 90
        self.a.swarm_mode = True

    def call(self, tool, **args):
        return self.a.dispatch({"name": tool, "args": args})

    def test_main_can_work_before_join_and_delivery_is_once(self):
        gate = threading.Event()
        launched = threading.Event()

        def investigate(child, task):
            launched.set()
            return "distinct outcome" if gate.wait(3) else "timeout"

        with patch.object(Agent, "run_task", investigate):
            result = self.call("spawn_agent", task="map callers")
            self.assertIn("explorer", result)
            self.assertTrue(launched.wait(1))
            item = self.a.subagents.items[0]
            self.assertEqual(item.max_steps, 10)
            self.assertFalse(item.done.is_set())
            self.assertIn(
                "追加",
                self.call("send_message", name=item.name, message="focus"),
            )
            gate.set()
            self.assertIn("distinct outcome", self.call("wait_agent", name=item.name))
            self.assertFalse(self.a.pending_reports())
            self.assertNotIn(
                "distinct outcome", self.call("wait_agent", name=item.name)
            )

    def test_final_join_and_no_duplicate_reports(self):
        a = self.a
        release = threading.Event()
        attempts = []

        def complete(system, messages, tools, allow):
            if "Swarm explorer" in system:
                self.assertTrue(release.wait(3))
                return providers.assistant(
                    "independent report", [], providers.make_usage(4, 3)
                )
            attempts.append(len(messages))
            if len(attempts) == 1:
                calls = [
                    {"name": "spawn_agent", "id": "c", "args": {"task": "investigate"}}
                ]
                return providers.assistant("", calls, providers.make_usage(3, 2))
            if len(attempts) == 2:
                release.set()
                return providers.assistant("early", [], providers.make_usage(2, 1))
            return providers.assistant("integrated", [], providers.make_usage(2, 1))

        a.provider.complete.side_effect = complete
        with patch("sevolo.agent.make_provider", return_value=a.provider):
            self.assertEqual(a.run_task("task"), "integrated")
        self.assertEqual(sum(m.get("source") == "subagent" for m in a.messages), 1)
        self.assertEqual(a.usage["input"] + a.usage["output"], 11)
        self.assertEqual(a.subagents.items[0].tokens(), 7)
        self.assertFalse(a.subagents.active())

    def test_evidence_registers_only_requested_fresh_lines(self):
        path = self.root / "f"
        path.write_text("aaa\nbbb\nccc\n")

        def investigate(child, task):
            return child.dispatch({"name": "read", "args": {"path": "f", "limit": 2}})

        with patch.object(Agent, "run_task", investigate):
            self.call("spawn_agent", name="reader", task="map")
            self.call("wait_agent", name="reader")
        args = {"name": "reader", "path": "f", "offset": 1, "limit": 1}
        self.assertIn("aaa", self.call("read_evidence", **args))
        with self.assertRaises(ValueError):
            self.a.files.run(
                "edit", {"path": "f", "old_string": "bbb", "new_string": "BBB"}
            )
        self.assertIn(
            "+",
            self.a.files.run(
                "edit", {"path": "f", "old_string": "aaa", "new_string": "AAA"}
            ),
        )
        with self.assertRaises(ValueError):
            self.call("read_evidence", **args)
        self.assertNotIn("ccc", self.call("read_evidence", **dict(args, offset=3)))

    def test_scoped_worker_and_role_config(self):
        self.a.config.update(swarm_roles={"worker": {"model": "small", "max_turns": 4}})
        self.assertIn("paths", self.call("spawn_agent", role="worker", task="change"))
        gate = threading.Event()
        self.addCleanup(gate.set)
        with patch.object(Agent, "run_task", lambda child, task: gate.wait(3) and "OK"):
            self.call(
                "spawn_agent", role="worker", name="w", task="change", paths=["a"]
            )
            self.assertIn(
                "占用",
                self.call("spawn_agent", role="worker", task="change", paths=["./a"]),
            )
            self.assertIn("拦截", self.call("write", path="a", content="bad"))
            gate.set()
            self.call("wait_agent", name="w")
        sub = self.a.subagents.get("w")
        self.assertEqual(sub.max_steps, 4)
        child = sub.agent
        self.assertEqual(child.config["model"], "small")
        for name, args in [
            ("write", {"path": "b", "content": "bad"}),
            ("bash", {"command": "touch b"}),
            ("remote", {}),
        ]:
            self.assertIn("拦截", child.dispatch({"name": name, "args": args}))
        self.assertIn(
            "+",
            child.dispatch({"name": "write", "args": {"path": "a", "content": "OK"}}),
        )
        self.assertFalse((self.root / "b").exists())

    def test_swarm_continues_past_old_limit_and_ignores_legacy_config(self):
        for cfg in ({}, {"swarm_max_tokens": 1}):
            with self.subTest(config=cfg):
                a = Agent(cfg, self.root)
                a.swarm_mode = True
                a.max_steps = 90
                a.provider.complete.side_effect = [
                    providers.assistant(
                        "",
                        [{"id": "r", "name": "spawn_agent", "args": {"task": "probe"}}],
                        providers.make_usage(5_000_000, 1),
                    ),
                    providers.assistant("done", [], providers.make_usage(2, 1)),
                    providers.assistant("done", [], providers.make_usage(2, 1)),
                ]
                child = Mock()
                child.complete.return_value = providers.assistant(
                    "report", [], providers.make_usage(3, 1)
                )
                with patch("sevolo.agent.make_provider", return_value=child):
                    self.assertEqual(a.run_task("continue"), "done")
                self.assertGreater(a.usage["input"], 5_000_000)
                self.assertEqual(a.subagents.items[0].tokens(), 4)
                self.assertFalse(a.limited)
                self.assertFalse(a.pending_reports())

    def test_role_restrictions(self):
        with patch.object(Agent, "run_task", return_value="ok"):
            for role, limit in [("reviewer", 12), ("verifier", 15)]:
                b = Agent({}, self.root)
                b.swarm_mode = True
                b.dispatch(
                    {"name": "spawn_agent", "args": {"task": "probe", "role": role}}
                )
                b.subagents.wait(b.subagents.items)
                sub = b.subagents.items[0]
                self.assertEqual(sub.max_steps, limit)
                self.assertTrue(sub.read_only)
                self.assertEqual(
                    {t["name"] for t in sub.agent.tool_specs()}, {"read", "bash"}
                )

    def test_stop_one_keeps_sibling_and_reports_once(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        with patch.object(Agent, "run_task", lambda child, task: gate.wait(3) and "ok"):
            for name in ["one", "two"]:
                self.call("spawn_agent", name=name, task="check")
            self.assertIn("单个", self.call("close_agent", name="all"))
            self.call("close_agent", name="one")
            gate.set()
            result = self.call("wait_agent")
            self.assertIn("已终止", result)
            self.assertEqual(self.a.subagents.get("two").status, "完成")
            self.assertFalse(self.a.pending_reports())

    def test_last_turn_drains_without_reset(self):
        a = self.a
        a.max_steps = 1
        a.provider.complete.side_effect = [
            providers.assistant(
                "",
                [{"name": "spawn_agent", "id": "s", "args": {"task": "probe"}}],
                providers.make_usage(4, 1),
            ),
            providers.assistant("summary", [], providers.make_usage(5, 1)),
        ]
        child = Mock()
        child.complete.return_value = providers.assistant(
            "proof", [], providers.make_usage(3, 1)
        )
        with patch("sevolo.agent.make_provider", return_value=child):
            self.assertEqual(a.run_task("task"), "summary")
        self.assertEqual(a.provider.complete.call_count, 2)
        self.assertFalse(a.provider.complete.call_args.args[-1])
        self.assertEqual(a.usage["input"] + a.usage["output"], 11)
        self.assertEqual(a.subagents.items[0].tokens(), 4)
        self.assertEqual(a.subagents.items[0].max_steps, 1)
        self.assertFalse(a.pending_reports())
        self.assertIn("proof", str(a.messages))

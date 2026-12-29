import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sevolo import cli, commands, providers, swarm
from sevolo.agent import Agent


class CoordinationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        stub = patch("sevolo.agent.make_provider", side_effect=lambda cfg: Mock())
        stub.start()
        self.addCleanup(stub.stop)
        quiet = patch("sevolo.swarm.ui.info")
        quiet.start()
        self.addCleanup(quiet.stop)
        self.a = Agent({}, self.cwd)
        self.a.max_steps = 90

    def test_auto_default_and_role_boundaries(self):
        a = self.a
        self.assertNotIn("Swarm mode is ON", a.build_system())
        self.assertIn("Swarm Auto", a.build_system())
        self.assertIn("spawn_agent", a.kernel.tools())
        commands.cmd_swarm(a, "on")
        self.assertIn("Swarm mode is ON", a.build_system())
        self.assertIn("explorer", a.build_system())
        self.assertIn("asynchronously", a.build_system())
        a.interactive = True
        self.assertIn("Interactive mode", a.build_system())
        self.assertIn("spawn_agent", [t["name"] for t in a.tool_specs()])
        commands.cmd_swarm(a, "off")
        self.assertNotIn("Swarm mode is ON", a.build_system())
        self.assertNotIn("spawn_agent", a.kernel.tools())
        commands.cmd_swarm(a, "auto")
        self.assertIn("spawn_agent", a.kernel.tools())
        self.assertIn("Swarm Auto", a.build_system())

    def test_legacy_tools_require_explicit_opt_in(self):
        a = self.a
        a.swarm_mode = True
        legacy = {"swarm", "agent_send", "agent_kill"}
        self.assertTrue(legacy.isdisjoint(t["name"] for t in a.tool_specs()))
        a.config["swarm_legacy_tools"] = True
        self.assertTrue(legacy.issubset(t["name"] for t in a.tool_specs()))
        sub = a.subagents.spawn("scan", "check", 8)
        a.dispatch({"name": "agent_send", "args": {"name": "scan", "message": "more"}})
        self.assertEqual(sub.inbox, ["more"])
        a.dispatch({"name": "agent_kill", "args": {"name": "all"}})
        self.assertTrue(sub.kill_event.is_set())
        a.swarm_mode = False
        self.assertTrue(legacy.isdisjoint(t["name"] for t in a.tool_specs()))

    def test_foreground_cannot_escape_or_repeat_reports(self):
        a = self.a
        a.swarm_mode = True
        a.mcp.get_tool_specs = Mock(return_value=[{"name": "external"}])
        other = a.subagents.spawn("earlier", "old task", 90)
        other.answer = "unrelated"
        other.done.set()
        jobs = [
            {"name": "map", "brief": "map callers", "role": "explorer"},
            {"name": "fix", "brief": "edit implementation"},
        ]
        with patch.object(Agent, "run_task", return_value="done"):
            board = swarm.run(a, {"workers": jobs, "verifier": "audit", "wait": False})
        self.assertNotIn("unrelated", board)
        self.assertEqual(board.count("done"), 3)
        self.assertEqual(len(a.subagents.collect_reports()), 1)
        self.assertFalse(a.pending_reports())
        reader, writer, verifier = a.subagents.items[1:]
        self.assertFalse(writer.agent.plan_mode)
        self.assertIn("edit", [t["name"] for t in writer.agent.tool_specs()])
        for sub in (reader, verifier):
            child = sub.agent
            self.assertTrue(child.plan_mode)
            self.assertNotIn("Swarm mode is ON", child.build_system())
            self.assertEqual({t["name"] for t in child.tool_specs()}, {"read", "bash"})
            for name, args in [
                ("write", {"path": "x", "content": "bad"}),
                ("bash", {"command": "touch x"}),
                ("external", {}),
            ]:
                self.assertIn("拦截", child.dispatch({"name": name, "args": args}))
            self.assertFalse((self.cwd / "x").exists())
        self.assertIn("verifier", verifier.agent.system_extra)
        self.assertIn("explorer", reader.agent.system_extra)

    def test_plan_inherited_by_writer(self):
        self.a.plan_mode = True
        with patch.object(Agent, "run_task", return_value="ok"):
            swarm.run(self.a, {"workers": [{"name": "test", "brief": "x", "role": "worker"}]})
        child = self.a.subagents.get("test").agent
        self.assertTrue(child.plan_mode)
        self.assertNotIn("write", [t["name"] for t in child.tool_specs()])

    def test_invalid_batch_does_not_start_partial_work(self):
        for invalid in ({"name": "all"}, {"name": "verifier"}, {"name": "two", "role": "admin"}):
            args = {"workers": [{"name": "one", "brief": "x"}, {"brief": "y", **invalid}]}
            self.assertIn("参数有误", swarm.run(self.a, args))
        self.assertEqual(self.a.subagents.items, [])

    def test_long_reports_leave_space_for_every_worker(self):
        jobs = [{"name": "worker" + str(i), "brief": "x"} for i in range(8)]
        with patch.object(Agent, "run_task", return_value="x" * 7000):
            board = swarm.run(self.a, {"workers": jobs, "verifier": "verify"})
        self.assertLessEqual(len(board), 4000)
        for name in [j["name"] for j in jobs] + ["verifier"]:
            self.assertIn(name, board)
        self.assertFalse(self.a.pending_reports())

    def test_nudge_only_once_without_polluting_history(self):
        a = self.a
        a.swarm_mode = True
        seen = []

        def complete(system, messages, tools, allow):
            seen.append("Swarm checkpoint" in system)
            calls = (
                [{"id": str(len(seen)), "name": "read", "args": {"path": "x"}}] if len(seen) < 9 else []
            )
            return providers.assistant("ok", calls, providers.make_usage())

        a.provider.complete.side_effect = complete
        with patch("sevolo.agent.ui.command"), patch("sevolo.agent.ui.output"):
            a.run_task("investigate")
        self.assertEqual(seen, [False] * 6 + [True, False, False])
        self.assertNotIn("Swarm checkpoint", str(a.messages))
        self.assertEqual(len([m for m in a.messages if m["role"] == "tool"]), 8)

    def test_checkpoint_skips_inactive_mode_and_prior_delegation(self):
        a = self.a
        a.current_step = 7
        msgs = [{"role": "assistant", "tool_calls": [{"name": "read"}]}, {"role": "tool"}] * 6
        self.assertFalse(swarm.needs_checkpoint(a, msgs))
        a.swarm_mode = True
        self.assertTrue(swarm.needs_checkpoint(a, msgs))
        msgs[0] = {"role": "assistant", "tool_calls": [{"name": "swarm"}]}
        self.assertFalse(swarm.needs_checkpoint(a, msgs))

    def test_active_names_and_limits(self):
        mgr = self.a.subagents
        args = {"workers": [{"name": "owner", "brief": "test"}]}
        old = mgr.spawn("owner", "earlier", 90)
        self.assertIn("重名", swarm.run(self.a, args))
        old.status = "完成"
        old.done.set()
        with patch.object(Agent, "run_task", return_value="ok"):
            swarm.run(self.a, args)
        self.assertIs(mgr.get("owner"), mgr.items[-1])
        for i in range(swarm.MAX_WORKERS):
            mgr.spawn(str(i), "busy", 90)
        self.assertIn("最多", swarm.run(self.a, args))

    def test_snapshot_plan_before_async_start(self):
        a = self.a
        a.plan_mode = True
        sub = a.subagents.spawn("reader", "read", 90)
        a.plan_mode = False
        child = swarm.make_child(a, "reader", swarm.WORKER_SECTION, 90, sub)
        self.assertTrue(child.plan_mode)
        self.assertNotIn("/plan off", child.build_system())
        self.assertNotIn("spawn_agent", [s["name"] for s in child.tool_specs()])

    def test_system_preview_and_targeted_status(self):
        a = self.a
        a.swarm_mode = True
        sub = a.subagents.spawn("map", "inspect callers", 90, role="explorer")
        sub.agent = Mock(usage={"input": 7, "output": 5, "cache_read": 4})
        sub.answer = "callers mapped"
        sub.status = "完成"
        sub.done.set()
        other = a.subagents.spawn("other", "unrelated", 90)
        other.answer = "other report"
        with patch("sevolo.commands.ui.plain") as show:
            commands.cmd_system(a, "")
            self.assertIn("Swarm mode is ON", show.call_args.args[0])
            commands.cmd_agents(a, "")
            self.assertIn("12 Token", str(show.call_args_list))
        detail = a.dispatch({"name": "agent_status", "args": {"name": "map"}})
        self.assertIn("callers mapped", detail)
        self.assertNotIn("other report", detail)
        self.assertFalse(sub.reported)

    def test_concurrent_investigation_then_verified_delivery(self):
        # Use real Agent loops and threads with a local stub for the model boundary.
        a = self.a
        a.swarm_mode = True
        barrier = threading.Barrier(2, timeout=5)
        requests = []
        jobs = [{"name": n, "brief": n, "role": "explorer"} for n in ("callers", "tests")]

        def reply(text, calls=()):
            return providers.assistant(text, list(calls), providers.make_usage(5, 3))

        def complete(system, messages, tools, allow):
            names = [tool["name"] for tool in tools]
            if "swarm" in names:
                requests.append(len(messages))
                if len(requests) == 1:
                    return reply(
                        "",
                        [
                            {
                                "name": "swarm",
                                "id": "s1",
                                "args": {"workers": jobs, "verifier": "review"},
                            }
                        ],
                    )
                self.assertEqual([m["role"] for m in messages], ["user", "assistant", "tool"])
                self.assertEqual(messages[-1]["tool_call_id"], "s1")
                self.assertIn("verified evidence", messages[-1]["content"])
                return reply("integrated")
            self.assertCountEqual(names, ["bash", "read"])
            if "Swarm explorer" in system:
                barrier.wait()
                return reply("found " + messages[0]["content"])
            self.assertIn("Swarm verifier", system)
            for job in jobs:
                self.assertIn("found " + job["name"], messages[0]["content"])
            return reply("verified evidence")

        # Exercise the original model-facing batch protocol via its compatibility mode.
        a.config["swarm_legacy_tools"] = True
        a.provider.complete.side_effect = complete
        with (
            patch("sevolo.agent.make_provider", return_value=a.provider),
            patch("sevolo.agent.ui.command"),
            patch("sevolo.agent.ui.output"),
        ):
            result = a.run_task("inspect")
        self.assertEqual(result, "integrated")
        self.assertEqual(requests, [1, 3])
        self.assertEqual(sum(s.tokens() for s in a.subagents.items), 24)
        self.assertEqual(a.usage["input"] + a.usage["output"], 16)
        self.assertFalse(a.pending_reports())

    def test_one_shot_flag_is_not_part_of_task(self):
        a = self.a
        with (
            patch.object(cli, "Agent", return_value=a),
            patch.object(
                cli, "load_config", return_value={"api_key": "offline", "api": "chat", "model": "mock"}
            ),
            patch.object(cli, "run_one") as run,
            patch.object(cli, "GUARD"),
            patch.object(cli, "HOME_DIR", self.cwd),
            patch.object(cli.session_store, "create"),
            patch.object(cli.session_store, "prune"),
            patch("sys.argv", ["sevolo", "--swarm", "inspect", "project"]),
        ):
            cli.main()
        self.assertTrue(a.swarm_mode)
        self.assertEqual(a.max_steps, 90)
        run.assert_called_once_with(a, "inspect project")

"""Offline tests of the planning plugin and the user-only handoff."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from sevolo import cli, commands, session, ui
from sevolo.agent import Agent
from sevolo.packages.planning import LIMIT, OPTIONS, ApprovedPlan


def call(name, **args):
    return dict(id=name, name=name, args=args)


def reply(*calls):
    return dict(role="assistant", text="", tool_calls=list(calls))


class PlanningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for target, value in (("sevolo.session.SESSIONS_DIR", self.root / "sessions"),
                              ("sevolo.agent.make_provider", Mock()), ("sevolo.ui.console", Mock())):
            stub = patch(target, value)
            stub.start()
            self.addCleanup(stub.stop)
        a = self.agent = Agent({"api": "chat", "model": "offline"}, self.root)
        a.load_extensions = Mock()
        self.addCleanup(a.kernel.close)
        self.old = a.session = session.create(self.root, "chat", "offline")
        self.flow = a.planning
        self.repl = Mock(pending=[], interrupted=False)

    def test_batch_switch_rechecks_permissions_and_stops_without_model_or_stdin(self):
        a = self.agent
        a.max_steps = 2
        self.assertFalse(a.plan_mode)
        self.assertTrue({"spawn_agent", "enter_plan_mode", "update_plan"} <= a.kernel.tools().keys())
        self.assertNotIn("submit_plan", a.kernel.tools())
        a.shell = Mock()
        a.call_model = Mock(side_effect=[
            reply(call("enter_plan_mode"), call("write", path="x", content="bad")),
            reply(call("submit_plan", plan="# 目标\n1. 验证 x"), call("bash", command="pwd")),
        ])
        with patch.object(ui, "confirm") as ask:
            answer = a.run_task("先做计划")
        ask.assert_not_called()
        a.shell.assert_not_called()
        self.assertEqual(a.call_model.call_count, 2)
        self.assertIn("Plan mode is read-only", a.call_model.call_args.args[0])
        self.assertIn("尚未执行", answer)
        self.assertTrue(a.plan_mode)
        self.assertFalse((self.root / "x").exists())
        results = [m for m in a.messages if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in results], ["enter_plan_mode", "write", "submit_plan", "bash"])
        self.assertIn("拦截", results[1]["content"])
        self.assertIn("未执行", results[-1]["content"])
        self.assertEqual(self.flow.read(), "# 目标\n1. 验证 x")
        self.assertTrue({"submit_plan", "spawn_agent"} <= a.kernel.tools().keys())
        for name in ("update_plan", "enter_plan_mode", "exit_plan_mode", "edit", "write", "/plan off"):
            self.assertNotIn(name, a.kernel.tools())
            self.assertIn("拦截", a.dispatch(call(name)))
        self.assertTrue(a.plan_mode)

    def test_worker_and_pending_reports(self):
        a = self.agent
        sub = a.subagents.spawn("writer", "work", 2, role="worker")
        self.assertIn("可写子任务", a.dispatch(call("enter_plan_mode")))
        self.assertFalse(a.plan_mode)
        sub.status = "完成"
        sub.done.set()
        a.dispatch(call("enter_plan_mode"))
        self.assertIn("wait_agent", a.dispatch(call("submit_plan", plan="test")))
        a.collect_reports()
        a.is_worker = True
        self.assertEqual(set(a.kernel.tools()), {"read", "bash"})
        self.assertIn("拦截", a.dispatch(call("submit_plan", plan="test")))
        a.plan_mode = False
        self.assertTrue({"update_plan", "enter_plan_mode", "spawn_agent"}.isdisjoint(a.kernel.tools()))

    def test_no_custom_path_no_overwrite_and_recheck_on_approval(self):
        a = self.agent
        self.flow.switch(True)
        for bad in (None, "", "\x1b[1m", "x" * (LIMIT+1)):
            a.dispatch(call("submit_plan", plan=bad))
            self.assertFalse(self.flow.submitted)
        a.dispatch(call("submit_plan", plan="first", path="../outside.md"))
        folder = self.root / ".sevolo" / "plans"
        first = folder / self.flow.state["file"]
        a.dispatch(call("submit_plan", plan="second"))
        self.assertEqual(first.read_text(encoding="utf-8"), "first")
        path = folder / self.flow.state["file"]

        def change(*args, **kwargs):
            path.write_text("changed", encoding="utf-8")
            return OPTIONS[0]

        self.repl.ask.side_effect = change
        with self.assertRaisesRegex(ValueError, "有变动"):
            self.flow.review(self.repl)
        self.assertIs(a.session, self.old)
        self.assertTrue(a.plan_mode)
        path.write_text("\x1b[1m", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.flow.read()
        self.flow.state["file"] = "../outside.md"
        with self.assertRaises(ValueError):
            self.flow.read()

    def test_linked_plan_directory_is_rejected(self):
        target = self.root / "elsewhere"
        target.mkdir()
        try:
            os.symlink(target, self.root / ".sevolo", target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.flow.switch(True)
        with self.assertRaises(ValueError):
            self.flow.submit({"plan": "proposal"})
        self.assertFalse(self.flow.submitted)
        self.assertFalse(list(target.iterdir()))

    def test_resume_progress_and_plan_are_per_session(self):
        a = self.agent
        steps = [dict(step="检查入口", status="completed"), dict(step="验证", status="in_progress")]
        self.assertIn("1/2", a.dispatch(call("update_plan", plan=steps)))
        for invalid in ([steps[1]] * 2, [{"step": "x", "status": "other"}], [steps[0]] * 41):
            a.dispatch(call("update_plan", plan=invalid))
            self.assertEqual(self.flow.state["steps"], steps)
        self.assertIn("进度 1/2  验证", a.kernel.render("panel"))
        commands.run_command(a, "/plan on")
        a.dispatch(call("submit_plan", plan="hello"))
        a.save_session()
        commands.run_command(a, "/new")
        self.assertFalse(self.flow.progress())
        self.assertFalse(a.plan_mode)
        a.resume_session(session.load(self.old.id))
        self.assertTrue(a.plan_mode)
        self.assertFalse(self.flow.submitted)
        self.assertEqual(self.flow.read(), "hello")
        with patch.object(ui, "plain") as plain:
            commands.run_command(a, "/todos")
            self.assertIn("[进行中] 验证", plain.call_args.args[0])
        commands.run_command(a, "/plan off")
        a.dispatch(call("update_plan", plan=[]))
        self.assertFalse(self.flow.progress())

    def test_fresh_handoff_invalidates_session_grants_and_does_not_parse_attachments(self):
        a = self.agent
        a.interactive = True
        a.shell = Mock(return_value="ok")
        bash = call("bash", command="git status")
        with patch.object(ui, "confirm", side_effect=["session", False]) as ask:
            a.dispatch(bash)
            a.dispatch(bash)
            self.assertEqual(ask.call_count, 1)
            self.flow.switch(True)
            self.flow.submit({"plan": "approved [image: missing.png]"})
            self.repl.ask.return_value = OPTIONS[0]
            approved = self.flow.review(self.repl)
            self.assertIsInstance(approved, ApprovedPlan)
            self.assertIn("拦截", a.dispatch(bash))
            self.assertEqual(ask.call_count, 2)
        a.interactive = False
        a.call_model = Mock(return_value=reply())
        a.run_task(approved)
        self.assertIn("[image: missing.png]", a.messages[0]["content"])
        self.assertIsNone(session.previous_input(a.messages, self.root))

    def test_no_swarm_cli_flag(self):
        a = self.agent
        with (patch.object(cli, "Agent", return_value=a),
              patch.object(cli, "load_config", return_value=dict(a.config, api_key="offline")),
              patch.object(cli, "run_one") as run, patch.object(cli, "GUARD"),
              patch.object(cli, "HOME_DIR", self.root),
              patch("sys.argv", ["sevolo", "--no-swarm", "solo"])):
            cli.main()
            run.assert_called_once_with(a, "solo")
            self.assertIs(a.swarm_mode, False)

    def test_unattended_submission_never_reads_stdin_and_next_task_resets_flag(self):
        a = self.agent
        a.plan_mode = True
        a.call_model = Mock(side_effect=[
            reply(call("submit_plan", plan="unattended")),
            reply(),
        ])
        with patch("builtins.input", side_effect=AssertionError("must not prompt")):
            self.assertIn("尚未执行", a.run_task("plan"))
            self.assertTrue(self.flow.submitted)
            self.assertIn("已切换到 Build", self.flow.switch(False))
            self.assertEqual(a.run_task("build"), "")
            self.assertFalse(self.flow.submitted)
            self.assertEqual(a.call_model.call_count, 2)

    def test_live_progress_reaches_model_prompt(self):
        a = self.agent
        a.dispatch(call("update_plan", plan=[dict(step="verify", status="in_progress")]))
        system = a.emit("request_prompt", a.build_system(), messages=[])
        self.assertIn("Session progress (reference only):\n1. [进行中] verify", system)
        a.dispatch(call("update_plan", plan=[]))
        self.assertNotIn("Session progress", a.emit("request_prompt", a.build_system(), messages=[]))

    def test_resume_refuses_active_children_and_bare_swarm_toggles_back_to_auto(self):
        a = self.agent
        sub = a.subagents.spawn("reader", "inspect", 2, role="explorer")
        with patch.object(ui, "info") as info:
            commands.run_command(a, "/resume some-id")
            self.assertIn("子任务", info.call_args.args[0])
        self.assertIs(a.session, self.old)
        sub.status = "完成"
        sub.done.set()
        a.collect_reports()
        commands.run_command(a, "/swarm")
        self.assertEqual(a.swarm_mode, False)
        commands.run_command(a, "/swarm")
        self.assertEqual(a.swarm_mode, "auto")
        self.assertIn("spawn_agent", a.kernel.tools())

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from sevolo import cli, commands, config, memory, ui
from sevolo.agent import Agent


class MemoryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.cwd, self.other = root / "one", root / "two"
        self.cwd.mkdir()
        self.other.mkdir()
        stack.enter_context(patch.object(config, "HOME_DIR", root / "home"))
        stack.enter_context(patch("sevolo.agent.make_provider"))
        stack.enter_context(patch.object(cli, "GUARD", None))
        for name in ("info", "plain", "error", "answer", "output", "command", "status"):
            stack.enter_context(patch.object(ui, name))
        self.agent = Agent({"api": "chat", "model": "offline"}, self.cwd)
        self.agent.interactive = True
        self.agent.load_extensions = lambda: None

    def test_default_never_opens_foreign_files_and_opt_in_reads_both(self):
        for name in ("AGENTS.md", "CLAUDE.md", "SEVOLO.md", "README.md"):
            (self.cwd / name).write_text("from-" + name)
        (self.cwd.parent / "AGENTS.md").write_text("parent-data")
        with patch.object(memory, "read", wraps=memory.read) as read:
            prompt = self.agent.build_system()
            self.assertEqual([c.args[0].name for c in read.call_args_list], ["SEVOLO.md"])
        self.assertIn("from-SEVOLO.md", prompt)
        for setting in (False, "false", "true", 1, None):
            self.agent.config["external_memory"] = setting
            self.assertNotIn("from-AGENTS", self.agent.build_system())
        commands.run_command(self.agent, "/memory compat on")
        prompt = self.agent.build_system()
        for name in ("AGENTS.md", "CLAUDE.md"):
            self.assertIn("from-" + name, prompt)
        self.assertNotIn("from-README", prompt)
        self.assertNotIn("parent-data", prompt)
        commands.run_command(self.agent, "/memory compat off")
        self.assertNotIn("from-CLAUDE", self.agent.build_system())

    def test_persistent_opt_in(self):
        config.HOME_DIR.mkdir()
        (config.HOME_DIR / "config.json").write_text('{"external_memory":true}')
        self.assertTrue(memory.external(config.load_config()))

    def test_scopes_and_shadowing(self):
        memory.save(self.cwd, "global", "maven", "general")
        memory.save(self.cwd, "project", "maven", "specific")
        self.assertEqual(memory.recall(self.cwd, "Maven build"), ["[project/maven]\nspecific"])
        self.assertEqual(memory.recall(self.other, "Maven build"), ["[global/maven]\ngeneral"])
        memory.forget(self.cwd, "project", "maven")
        self.assertIn("general", memory.recall(self.cwd, "maven")[0])

    def test_lazy_selection_and_explicit_topic(self):
        for n in range(8):
            memory.save(self.cwd, "project", f"缓存-{n}", f"memo{n}")
        with patch.object(memory, "read", wraps=memory.read) as read:
            self.assertFalse(memory.recall(self.cwd, "other task"))
            read.assert_not_called()
            result = memory.recall(self.cwd, [{"type": "image", "data": "memo"},
                                              {"type": "text", "text": "处理缓存 @缓存-7"}])
            self.assertEqual(read.call_count, 3)
            self.assertIn("memo7", result[0])

    def test_invalid_topics_and_duplicate_writes(self):
        for topic in ("../other", "a/b", ".env", "nul", "a" * 65):
            with self.assertRaises(ValueError):
                memory.save(self.cwd, "project", topic, "bad")
        memory.save(self.cwd, "project", "one", "original")
        with self.assertRaises(ValueError):
            memory.save(self.cwd, "project", "one", "replacement")
        self.assertIn("original", memory.recall(self.cwd, "one")[0])

    def test_symlink_and_bound(self):
        target = self.other / "secret"
        target.write_text("outside")
        try:
            (self.cwd / "AGENTS.md").symlink_to(target)
            (self.cwd / ".sevolo").symlink_to(self.other, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks not supported")
        (self.cwd / "CLAUDE.md").write_text("a" * 4000 + "tail-marker")
        result = memory.context(self.cwd, {"external_memory": True}, "x")
        self.assertNotIn("outside", result)
        self.assertNotIn("tail-marker", result)
        with self.assertRaises(ValueError):
            memory.save(self.cwd, "project", "example", "x")

    def test_manual_commands_and_plan(self):
        cmd = lambda line: commands.run_command(self.agent, "/memory " + line)
        cmd("add global 项目构建 首先检查工具链版本")
        cmd("show global 项目构建")
        ui.plain.assert_called_with("首先检查工具链版本")
        self.agent.plan_mode = True
        cmd("forget global 项目构建")
        ui.error.assert_called_once()
        self.agent.plan_mode = False
        cmd("forget global 项目构建")
        self.assertFalse(list(memory.topics(self.cwd)))

    def run_lesson(self, code):
        call = dict(name="bash", args={"command": "demo"}, id="first")
        self.agent.dispatch = lambda _: f"exit={code}\nresult"
        self.agent.call_model = Mock(side_effect=[
            dict(role="assistant", text="", tool_calls=[call]),
            dict(role="assistant", text="done\nMemory: Java-build | verify toolchain", tool_calls=[])])
        return cli.run_one(self.agent, "task")

    def test_lesson_requires_confirmation_and_is_recalled_next_turn(self):
        self.assertTrue(self.run_lesson(0))
        self.assertFalse(list(memory.topics(self.cwd)))
        commands.run_command(self.agent, "/memory save project")
        self.assertIsNone(self.agent.pending_lesson)
        self.agent.call_model = Mock(return_value=dict(role="assistant", text="done", tool_calls=[]))
        self.agent.run_task("Java build")
        self.assertIn("[project/Java-build]\nverify toolchain", self.agent.call_model.call_args.args[0])
        self.agent.run_task("CSS")
        self.assertNotIn("verify toolchain", self.agent.call_model.call_args.args[0])

    def test_no_candidate_after_failed_command_or_rollback(self):
        self.run_lesson(1)
        self.assertIsNone(self.agent.pending_lesson)
        with patch.object(cli, "GUARD") as guard:
            guard.task_finished.return_value = False
            self.assertFalse(self.run_lesson(0))
            self.assertIsNone(self.agent.pending_lesson)

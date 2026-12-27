import os
import re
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
        self.home = root / "user"
        stack.enter_context(patch.object(Path, "home", return_value=self.home))
        self.cwd, self.other = root / "one", root / "two"
        self.cwd.mkdir()
        self.other.mkdir()
        base = root / "claude"
        stack.enter_context(patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(base), CLAUDE_CODE_PROJECT_DIR_NAME=""))
        key = re.sub(r"[^a-zA-Z0-9]", "-", str(self.cwd.resolve()))
        self.auto = base / "projects" / key / "memory"
        self.auto.mkdir(parents=True)
        stack.enter_context(patch.object(config, "HOME_DIR", self.home / ".sevolo"))
        stack.enter_context(patch("sevolo.agent.make_provider"))
        stack.enter_context(patch.object(cli, "GUARD", None))
        for name in ("info", "plain", "error", "answer", "output", "command", "status"):
            stack.enter_context(patch.object(ui, name))
        self.agent = Agent({"api": "chat", "model": "offline"}, self.cwd)
        self.agent.interactive = True
        self.agent.load_extensions = lambda: None

    def test_independent_global_and_project_fallback(self):
        files = [(".sevolo", "SEVOLO.md"), (".claude", "CLAUDE.md"), (".codex", "AGENTS.md")]
        for directory, name in files:
            (self.home / directory).mkdir(parents=True)
            (self.home / directory / name).write_text("global-rule-" + name)
        for directory, name in files:
            for _, local in files:
                (self.cwd / local).write_text("project-rule-" + local)
            for _, local in files:
                for enabled in (False, True):
                    self.agent.config["claude_auto_memory"] = enabled
                    prompt = self.agent.build_system()
                    self.assertEqual(prompt.count("global-rule-"), 1)
                    self.assertEqual(prompt.count("project-rule-"), 1)
                    self.assertLess(prompt.index("global-rule-" + name), prompt.index("project-rule-" + local))
                    self.assertIn("Workspace guidance takes precedence", prompt)
                (self.cwd / local).unlink()
            self.assertIn("global-rule-" + name, self.agent.build_system())
            (self.home / directory / name).unlink()

    def test_memory_status_and_unreadable_global_guidance(self):
        config.HOME_DIR.mkdir(parents=True)
        (config.HOME_DIR / "SEVOLO.md").write_text("  ")
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "CLAUDE.md").write_bytes(b"\xff")
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "agents.md").write_text("codex-default")
        (self.cwd / "CLAUDE.md").write_text("project-default")
        commands.run_command(self.agent, "/memory")
        self.assertIn("codex-default", self.agent.build_system())
        info = str(ui.info.call_args_list).lower()
        self.assertIn("~/.codex/agents.md", info)
        self.assertIn("项目说明 claude.md", info)
        self.assertNotIn("codex-default", info)

    def test_root_guidance_fallback_independent_of_compat(self):
        (self.cwd / ".git").mkdir()
        self.agent.cwd = self.cwd / "src"
        self.agent.cwd.mkdir()
        names = ("SEVOLO.md", "CLAUDE.md", "AGENTS.md")
        for name in (*names, "README.md"):
            (self.cwd / name).write_text("from-" + name)
        for name in names:
            for setting in ("off", "on"):
                commands.run_command(self.agent, "/memory compat " + setting)
                system = self.agent.build_system()
                self.assertIn("from-" + name, system)
                self.assertEqual(system.count("from-"), 1)
            (self.cwd / name).unlink()
        self.assertNotIn("from-", self.agent.build_system())

    def test_no_parent_search_outside_git_and_lowercase(self):
        (self.cwd.parent / "CLAUDE.md").write_text("parent-data")
        (self.cwd / "claude.md").write_text("local-data")
        system = self.agent.build_system()
        self.assertIn("local-data", system)
        self.assertNotIn("parent-data", system)

    def test_auto_memory_only_when_explicitly_enabled(self):
        (self.cwd / "CLAUDE.md").write_text("workspace-rule")
        (self.auto / "MEMORY.md").write_text("[Maven build](feedback_test.md)\n[CSS](other.md)")
        (self.auto / "feedback_test.md").write_text("use JDK 21")
        (self.auto / "other.md").write_text("irrelevant detail")
        with patch.object(memory, "claude_directory", side_effect=AssertionError):
            self.agent.config["external_memory"] = True
            for value in (False, "false", "true", 1, None):
                self.agent.config["claude_auto_memory"] = value
                system = self.agent.build_system("Maven")
                self.assertIn("workspace-rule", system)
                self.assertNotIn("feedback_test", system)
        commands.run_command(self.agent, "/memory compat on")
        system = self.agent.build_system("Maven")
        self.assertIn("workspace-rule", system)
        self.assertIn("use JDK 21", system)
        self.assertNotIn("irrelevant detail", system)
        self.assertNotIn("use JDK 21", self.agent.build_system("CSS"))
        self.assertNotIn("feedback_test", memory.context(self.other, self.agent.config, "Maven"))
        commands.run_command(self.agent, "/memory compat off")
        system = self.agent.build_system("Maven")
        self.assertNotIn("feedback_test", system)
        self.assertIn("workspace-rule", system)

    def test_override_and_untrusted_index(self):
        (self.other / "outside.md").write_text("private-body")
        (self.auto / "MEMORY.md").write_text("[outside](../outside.md)\n" + "item\n" * 199 + "over-limit")
        settings = {"claude_auto_memory": True, "claude_memory_dirs": {
            self.other.resolve().as_posix(): str(self.auto)}}
        context = memory.context(self.other, settings, "outside")
        self.assertIn("item", context)
        self.assertNotIn("over-limit", context)
        self.assertNotIn("private-body", context)
        self.assertNotIn("item", memory.context(self.other, {"claude_auto_memory": True}, "outside"))

    def test_persistent_opt_in(self):
        config.HOME_DIR.mkdir(parents=True)
        (config.HOME_DIR / "config.json").write_text('{"claude_auto_memory":true}')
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
        target.write_text("private-symlink-body")
        try:
            (self.cwd / "AGENTS.md").symlink_to(target)
            (self.cwd / ".sevolo").symlink_to(self.other, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks not supported")
        (self.cwd / "CLAUDE.md").write_text("a" * 9000 + "tail-marker")
        (self.auto / "MEMORY.md").write_text("[x](outside.md)")
        (self.auto / "outside.md").symlink_to(target)
        result = memory.context(self.cwd, {"claude_auto_memory": True}, "outside")
        self.assertNotIn("private-symlink-body", result)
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

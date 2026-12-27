import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sevolo import codex_memory, commands, config, memory, ui


class CodexMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "demo"
        self.root.mkdir()
        (self.root / ".git").mkdir()
        self.store = self.home / ".codex" / "memories_v2"
        self.store.mkdir(parents=True)
        self.prefs = self.store / "memory_summary.md"
        self.prefs.write_text("v1\n## User Profile\npersonal-data\n## User preferences\nprefer concise\n"
                              "## General Tips\nunrelated\n## What's in Memory\n")
        self.settings = {"codex_auto_memory": True}
        self.agent = SimpleNamespace(config=self.settings, cwd=self.root, pending_lesson=None)
        for mock in (patch.dict(os.environ, CODEX_HOME=""), patch.object(Path, "home", return_value=self.home),
                     patch.object(config, "HOME_DIR", self.home / ".sevolo"), patch.object(ui, "info")):
            mock.start()
            self.addCleanup(mock.stop)

    def context(self, query="Maven"):
        return memory.context(self.root, self.settings, query)

    def test_independent_switches_and_alias(self):
        with patch.object(memory, "claude_notes", return_value=["claude-marker"]):
            for claude in ("off", "on"):
                for codex in ("on", "off"):
                    commands.run_command(self.agent, "/memory compat claude " + claude)
                    commands.run_command(self.agent, "/memory compat codex " + codex)
                    system = self.context()
                    self.assertEqual("prefer concise" in system, codex == "on")
                    self.assertEqual("claude-marker" in system, claude == "on")
            commands.run_command(self.agent, "/memory compat codex on")
            commands.run_command(self.agent, "/memory compat off")
            self.assertIn("prefer concise", self.context())
            self.assertNotIn("claude-marker", self.context())
            commands.run_command(self.agent, "/memory")
            self.assertIn("Codex 自动记忆 开启", str(ui.info.call_args_list))

    def test_disabled_does_not_inspect_store(self):
        with patch.object(codex_memory, "directory", side_effect=AssertionError):
            self.settings.clear()
            self.context()
            for value in ("true", 1, False, None):
                self.settings["codex_auto_memory"] = value
                self.context()
                commands.run_command(self.agent, "/memory")

    def test_config_and_store_selection(self):
        config.HOME_DIR.mkdir()
        (config.HOME_DIR / "config.json").write_text('{"codex_auto_memory": true}')
        self.assertTrue(codex_memory.enabled(config.load_config()))
        self.assertFalse(memory.external(config.load_config()))
        v1 = self.store.parent / "memories"
        v1.mkdir()
        (v1 / "MEMORY.md").write_text("registry")
        self.assertEqual(codex_memory.directory(self.settings), v1)
        self.settings["codex_memory_version"] = "v2"
        self.assertEqual(codex_memory.directory(self.settings), self.store)
        with patch.dict(os.environ, CODEX_HOME=str(self.home / "custom")):
            self.assertIsNone(codex_memory.directory(self.settings))
            target = self.home / "custom" / "memories_v2"
            target.mkdir(parents=True)
            (target / "memory_summary.md").write_text("## User preferences\ncustom-value")
            self.assertIn("custom-value", self.context())

    def test_scoped_registry_and_mixed_groups(self):
        registry = self.store / "MEMORY.md"
        registry.write_text(
            f"# Task Group: Maven\napplies_to: cwd={self.root}; reuse_rule=local\n## Task 1: use JDK21\n"
            f"# Task Group: Maven\n- rollout_summaries/a.md (cwd={self.root}-other, updated_at=x)\nwrong-repo\n"
            f"# Task Group: Maven\n- a (cwd={self.root}, updated_at=x)\n- b (cwd={self.home}, updated_at=x)\nmixed-data\n"
            "# Task Group: Maven\nunscoped-data\n")
        system = self.context()
        self.assertIn("JDK21", system)
        for text in ("mixed-data", "wrong-repo", "unscoped-data", "personal-data", "unrelated"):
            self.assertNotIn(text, system)
        self.assertNotIn("JDK21", self.context("CSS"))

    def test_v2_selects_only_matching_summary_in_same_worktree(self):
        folder = self.store / "rollout_summaries"
        folder.mkdir()
        with self.prefs.open("a") as index:
            for name, cwd, label in (("a", self.root / "sub", "Maven"), ("b", self.home, "Maven"),
                                     ("c", self.root, "Other"), ("d", self.root, "Maven")):
                index.write(f"- rollout_summaries/{name}.md — {label} task; thread_id=private-id\n")
                if name != "d":
                    (folder / (name + ".md")).write_text(
                        f"thread_id: private-id\nrollout_path: hidden\ncwd: {cwd}\n\nmemory-{name}")
            index.write("- rollout_summaries/../escape.md — Maven\n")
        (self.store / "escape.md").write_text(f"cwd: {self.root}\n\noutside")
        (self.store / "raw_memories.md").write_text("raw-data")
        result = self.context()
        self.assertIn("memory-a", result)
        for text in ("memory-b", "memory-c", "hidden", "private-id", "outside", "raw-data"):
            self.assertNotIn(text, result)
        self.assertNotIn("memory-a", self.context("Other"))

    def test_subdirectories_nested_repos_and_budget(self):
        nested = self.root / "vendor"
        nested.mkdir()
        (nested / ".git").mkdir()
        registry = self.store / "MEMORY.md"
        data = f"# Task Group: Maven\napplies_to: cwd={nested}; reuse_rule=local\nother-checkout\n"
        for i in range(6):
            data += f"# Task Group: Maven {i}\napplies_to: cwd={self.root}; reuse_rule=local\n" + "a" * 1500 + "\n"
        registry.write_text(data)
        system = memory.context(self.root / "src", self.settings, "Maven")
        self.assertNotIn("other-checkout", system)
        self.assertEqual(system.count("[Codex / MEMORY.md]"), 3)
        self.assertNotIn("a" * 1201, system)
        self.assertEqual(registry.read_text(), data)

    def test_symlink_not_followed(self):
        self.prefs.unlink()
        source = self.home / "private.md"
        source.write_text("## User preferences\nprivate-data")
        try:
            self.prefs.symlink_to(source)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertNotIn("private-data", self.context())

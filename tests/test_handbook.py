import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sevolo import commands, handbook, prompt, snapshot
from sevolo.bash import run_bash
from sevolo.plan import violation


class HandbookTests(unittest.TestCase):
    def test_prompt_is_an_index_not_the_manual(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "SEVOLO.md").write_text("project-specific", encoding="utf-8")
            agent = SimpleNamespace(plan_mode=True, config={"api_key": "never-show-this"},
                                    snapshot_ready=False, repl=SimpleNamespace(branch="feat/example"))
            with patch.object(handbook, "read", side_effect=AssertionError):
                system = prompt.build_system_prompt(cwd, agent)
            for fact in (cwd.as_posix(), prompt.PACKAGE.as_posix(), Path(sys.executable).as_posix(),
                         "Plan (read-only)", "snapshot failed", "feat/example", "project-specific",
                         "user's language", "--verify-self"):
                self.assertIn(fact, system)
            self.assertNotIn("never-show-this", system)
            for name in handbook.GUIDES:
                self.assertIn(name + ".md", system)
                self.assertNotIn(handbook.read(name), system)

    def test_one_bash_read_per_guide(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Sevolo user's guides"
            root.mkdir()
            for name in handbook.GUIDES:
                (root / (name + ".md")).write_text(handbook.read(name), encoding="utf-8")
            with patch.object(handbook, "ROOT", root):
                for line, name in zip(handbook.index().splitlines(), handbook.GUIDES):
                    command = line.split("Read with bash: ")[1]
                    self.assertIsNone(violation(command))
                    result = run_bash(command, Path(tmp))
                    self.assertEqual(result, "exit=0\n" + handbook.read(name))
                    self.assertLess(len(result), 4000)

    def test_guide_command_is_local_and_allowlisted(self):
        with patch.object(commands.ui, "plain") as show, patch.object(commands.ui, "error") as error:
            commands.run_command(None, "/guide verification")
            show.assert_called_once_with(handbook.read("verification"))
            commands.run_command(None, "/guide ../prompt.py")
            error.assert_called_once()

    def test_source_verification_rejects_empty_and_failing_suites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(snapshot.verify_self(root)[0])
            (root / "pyproject.toml").touch()
            (root / "sevolo").mkdir()
            (root / "tests").mkdir()
            test = root / "tests" / "test_example.py"
            test.touch()
            with patch.object(snapshot, "self_check", return_value=(True, "offline ok")):
                self.assertFalse(snapshot.verify_self(root)[0])
                test.write_text("import unittest\nclass T(unittest.TestCase):\n def test_it(self): self.fail('red')")
                ok, log = snapshot.verify_self(root)
                self.assertFalse(ok)
                self.assertIn("red", log)

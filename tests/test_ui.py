import re
import unittest
from pathlib import Path

from prompt_toolkit.document import Document
from rich.cells import cell_len

from sevolo import ui
from sevolo.repl import CommandCompleter


class TerminalTests(unittest.TestCase):
    def test_welcome_fits(self):
        for width in (32, 40, 55, 56, 82):
            rendered = ui.to_ansi(ui.welcome(width, 24), width)
            plain = re.sub(r"\x1b\[[0-9;]*m", "", rendered)
            self.assertIn("Sevolo" if width < 56 else "/resume", plain)
            self.assertTrue(all(cell_len(row) <= width for row in plain.splitlines()))

    def test_filter_by_description(self):
        matches = CommandCompleter(Path.cwd()).get_completions(Document("/工具"), None)
        self.assertIn("/tools", [item.text for item in matches])

    def test_context_uses_model_window_only(self):
        from types import SimpleNamespace
        from sevolo.repl import context_label

        agent = SimpleNamespace(context_tokens=8000, config={"model": "demo"})
        self.assertEqual(context_label(agent), "上下文 8.0k")
        for limits in (None, 32000, {"other": 32000}, {"demo": 0}, {"demo": "bad"}):
            agent.config["context_windows"] = limits
            self.assertNotIn("%", context_label(agent))
        agent.config["context_windows"] = {"demo": 32000}
        self.assertIn("25%", context_label(agent))

    def test_git_branch(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from sevolo.repl import git_branch

        with TemporaryDirectory() as directory, patch("sevolo.repl.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "feat/ui\n"
            self.assertEqual(git_branch(directory), "feat/ui")
            run.return_value.returncode = 1
            self.assertEqual(git_branch(directory), "detached")
            run.return_value.returncode = 128
            self.assertEqual(git_branch(directory), "")
            run.side_effect = FileNotFoundError
            self.assertEqual(git_branch(directory), "")

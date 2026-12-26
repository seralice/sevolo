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

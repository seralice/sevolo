import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from prompt_toolkit.document import Document

from sevolo import config, toolbox
from sevolo.prompt import list_tools
from sevolo.repl import CommandCompleter


class ToolboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name) / "repo"
        home = patch.object(config, "HOME_DIR", Path(tmp.name) / "home")
        home.start()
        self.addCleanup(home.stop)
        dirs = toolbox.directories(self.cwd)
        self.local = dirs["project"] / "count lines.sh"
        self.shared = dirs["global"] / self.local.name
        self.local.parent.mkdir(parents=True)
        self.local.write_text("#!/bin/bash\n# Count lines\nwc -l\n")
        self.local.chmod(0o750)

    def test_round_trip(self):
        before = self.local.stat().st_mode
        self.assertIn("[project]", list_tools(self.cwd))
        toolbox.move(self.cwd, "global", self.local.name)
        self.assertFalse(self.local.exists())
        self.assertIn("[global]", list_tools(self.cwd))
        toolbox.move(self.cwd, "project", self.local.name)
        self.assertFalse(self.shared.exists())
        self.assertEqual(self.local.stat().st_mode, before)
        self.assertIn("Count lines", self.local.read_text())

    def test_conflict(self):
        self.shared.parent.mkdir(parents=True)
        self.shared.write_text("keep")
        with self.assertRaises(FileExistsError):
            toolbox.move(self.cwd, "global", self.local.name)
        self.assertEqual(self.shared.read_text(), "keep")
        self.assertTrue(self.local.exists())

    def test_invalid_names(self):
        for name in ("../x", "a/b", r"a\b", ".env", "", "/tmp/x"):
            with self.assertRaises(ValueError):
                toolbox.move(self.cwd, "global", name)

    def test_completion(self):
        completer = CommandCompleter(self.cwd)
        def options(text):
            return [item.text for item in completer.get_completions(Document(text), None)]
        self.assertEqual(options("/tools g"), ["global "])
        self.assertEqual(options("/tools global count"), [self.local.name])
        self.assertEqual(options("/tools project "), [])
        self.assertEqual(options("/chec"), ["/check"])

    def test_sevolo_directories_and_config(self):
        self.assertEqual(self.local.parent, self.cwd / ".sevolo" / "tools")
        config.HOME_DIR.mkdir()
        (config.HOME_DIR / "config.json").write_text('{"model": "from-file"}', encoding="utf-8")
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(config.load_config()["model"], "from-file")
        with patch.dict("os.environ", {"SEVOLO_MODEL": "override"}, clear=True):
            self.assertEqual(config.load_config()["model"], "override")

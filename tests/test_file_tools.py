from functools import partial
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sevolo import ui
from sevolo.agent import Agent
from sevolo.file_tools import Files, NAMES
from sevolo.tool_view import ToolView, diff_text


class FileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "demo.py"
        self.args = {"path": "demo.py"}
        self.files = Files(tmp.name)
        self.path.write_bytes(b"a\r\nb\r\nc\r\n")

    def test_edit(self):
        args = dict(self.args, old_string="b\n", new_string="")
        with self.assertRaises(ValueError):
            self.files.run("edit", args)
        self.assertIn("2 │ b", self.files.run("read", self.args))
        result = self.files.run("edit", args)
        self.assertEqual(self.path.read_bytes(), b"a\r\nc\r\n")
        self.assertIn("   2      │ - b", diff_text(result).plain)
        self.assertIn("   3    2 │   c", diff_text(result).plain)

    def test_ranges(self):
        page = self.files.run("read", dict(self.args, offset=2, limit=1))
        self.assertIn("2 │ b", page)
        self.assertIn("offset=3", page)
        self.assertNotIn("│ c", page)
        with self.assertRaises(ValueError):
            self.files.run("edit", dict(self.args, old_string="c", new_string="x"))
        with self.assertRaises(ValueError):
            self.files.run("write", dict(self.args, content="x"))
        self.files.run("read", dict(self.args, offset=3))
        self.files.run("read", dict(self.args, limit=1))
        self.files.run("write", dict(self.args, content="x"))
        self.assertEqual(self.path.read_bytes(), b"x")

    def test_read_limits(self):
        for opts in ({"offset": 0}, {"offset": 4}, {"limit": -1}, {"limit": True}):
            with self.assertRaises(ValueError):
                self.files.run("read", dict(self.args, **opts))
        self.path.write_text("x\n" * 1000 + "last", encoding="utf8")
        self.assertLess(len(self.files.run("read", self.args)), 4000)
        with self.assertRaises(ValueError):
            self.files.run("edit", dict(self.args, old_string="last", new_string="end"))

    def test_overlap_and_stale_ranges(self):
        self.files.run("read", self.args)
        pair = dict(old_string="b", new_string="x")
        for edits in ([], [pair, dict(pair, old_string="a\nb")], [pair, {}]):
            with self.assertRaises(ValueError):
                self.files.run("edit", dict(self.args, edits=edits))
        self.assertEqual(self.path.read_bytes(), b"a\r\nb\r\nc\r\n")
        self.path.write_bytes(b"a\nb\nz")
        self.files.run("read", dict(self.args, offset=3))
        with self.assertRaises(ValueError):
            self.files.run("edit", dict(self.args, **pair))

    def test_batch_original(self):
        self.assertEqual(NAMES, {"read", "write", "edit"})
        self.files.run("read", self.args)
        edits = [dict(old_string="b", new_string="a"), dict(old_string="a", new_string="b")]
        self.files.run("edit", dict(self.args, edits=edits))
        self.assertEqual(self.path.read_bytes(), b"b\r\na\r\nc\r\n")
        self.files.run("edit", dict(self.args, edits=edits))
        self.assertEqual(self.path.read_bytes(), b"a\r\nb\r\nc\r\n")

    def test_shifted_ranges(self):
        self.files.run("read", dict(self.args, limit=1))
        self.files.run("read", dict(self.args, offset=3))
        edits = [dict(old_string="a", new_string="新\n行"), dict(old_string="c", new_string="末尾")]
        self.files.run("edit", dict(self.args, edits=edits))
        self.files.run("edit", dict(self.args, old_string="新\n", new_string=""))
        self.files.run("edit", dict(self.args, old_string="末尾", new_string="尾"))
        with self.assertRaises(ValueError):
            self.files.run("edit", dict(self.args, old_string="b", new_string="B"))
        with self.assertRaises(ValueError):
            self.files.run("write", dict(self.args, content="x"))
        self.path.write_bytes(b"external")
        with self.assertRaises(ValueError):
            self.files.run("edit", dict(self.args, old_string="external", new_string="x"))

    def test_diff(self):
        self.files.run("read", dict(self.args, limit=1))
        self.files.run("read", dict(self.args, offset=3))
        edits = [dict(old_string="a", new_string="A"), dict(old_string="x", new_string="C")]
        with self.assertRaises(ValueError):
            self.files.run("edit", dict(self.args, edits=edits))
        self.assertEqual(self.path.read_bytes(), b"a\r\nb\r\nc\r\n")
        edits[1]["old_string"] = "c"
        result = self.files.run("edit", dict(self.args, edits=edits))
        self.assertEqual(self.path.read_bytes(), b"A\r\nb\r\nC\r\n")
        with patch.object(ui, "Console", side_effect=partial(ui.Console, no_color=False)):
            ansi = ui.to_ansi(diff_text(result), 80)
        self.assertIn("255;137;143", ansi)
        self.assertIn("168;237;171", ansi)
        self.assertIn("+2  -2", diff_text(result).plain)

    def test_write(self):
        self.files.run("read", self.args)
        self.path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.files.run("write", dict(self.args, content=""))
        with self.assertRaises(ValueError):
            self.files.run("write", {"path": "../escape", "content": ""})
        output = self.files.run("write", {"path": "new.py", "content": "中文\n" * 25})
        with patch.object(ui, "folded") as display:
            view = ToolView()
            view.end(view.begin("write", {"path": "new.py"}, "", "write new.py"), output)
            small, full = display.call_args.args
            self.assertIn("另有", small.plain)
            self.assertEqual(full.plain.count("+ 中文"), 25)

    def test_search_hint(self):
        from sevolo.prompt import search_hint
        with patch("sevolo.prompt.shutil.which", return_value=None):
            self.assertIn("git grep -n", search_hint())
            self.assertNotIn("rg -n", search_hint())
        with patch("sevolo.prompt.shutil.which", return_value="/bin/rg"):
            self.assertIn("rg -n", search_hint())

    def test_plan(self):
        with patch("sevolo.agent.make_provider"):
            a = Agent({}, self.path.parent)
        self.assertTrue(NAMES <= {t["name"] for t in a.tool_specs()})
        a.plan_mode = True
        self.assertIn("│ a", a.dispatch({"name": "read", "args": self.args}))
        for name in NAMES - {"read"}:
            self.assertIn("拦截", a.dispatch({"name": name, "args": self.args}))

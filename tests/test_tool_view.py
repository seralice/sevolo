import re
import time
import unittest
from unittest.mock import patch

from rich.cells import cell_len

from sevolo import ui
from sevolo.tool_view import Entry, ToolView


class ToolViewTests(unittest.TestCase):
    def setUp(self):
        self.entry = Entry(1, "Bash", "example", time.monotonic())

    def test_summary_and_status(self):
        for result, expected in [
            ("exit=0\n", "完成"), ("exit=-9\n", "exit=-9"), ("已被拦截:只读模式", "拦截"),
            ("命令超过 30 秒未结束，已终止", "超时"), ("工具:example,执行出错:bad", "出错"),
            (None, "中断"),
        ]:
            self.assertEqual(self.entry.finish(result).status, expected)
        failed = self.entry.finish("exit=2\nfirst\nmiddle\nfinal\nerror")
        summary = ui.to_ansi(failed.summary(60), 60)
        self.assertNotIn("first", summary)
        self.assertIn("error", summary)
        self.assertIn("另有 1 行", summary)
        self.assertIn("first", failed.output)

    @patch.object(ui.console, "print")
    def test_overlapping_calls_and_eviction(self, _):
        view = ToolView()
        a = view.begin("bash", {}, "worker", "first")
        view.toggle()
        b = view.begin("search", {"query": "x"}, "", "search")
        view.end(b, "second")
        self.assertIn("运行中", view.render(80, 24)[0][1])
        view.end(a, "exit=0\none")
        self.assertIn("one", str(view.render(80, 24)))
        self.assertIn("[worker]", str(view.render(80, 24)))
        view.move(1)
        self.assertIn("second", str(view.render(80, 24)))
        for n in range(52):
            view.begin("bash", {}, "", str(n))
        view.render(80, 24)
        self.assertEqual(view.selected, view.entries[0].number)
        self.assertEqual(len(view.entries), 50)
        view.clear()
        self.assertIsNone(view.selected)
        self.assertFalse(view.render(80, 24))

    @patch.object(ui.console, "print")
    def test_narrow_and_untrusted_output(self, _):
        view = ToolView()
        item = view.begin("bash", {}, "", "命令" * 20)
        view.end(item, "exit=0\n\x1b[31m红色\x1b[0m\x07\n" + "测试" * 50)
        view.toggle()
        self.assertIn("红色", view.entries[-1].output)
        self.assertNotRegex(view.entries[-1].output, re.compile(r"[\x07\x1b]"))
        for width in (24, 40, 82):
            lines = view.render(width, 24)
            self.assertTrue(all(cell_len(value.lstrip("\n")) <= width for _, value in lines))

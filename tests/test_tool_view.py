import re
import time
import unittest
from unittest.mock import patch

from rich.cells import cell_len

from sevolo import ui
from sevolo.transcript import Transcript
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

    def render(self, log, width=80, height=100):
        content = log.create_content(width, height)
        return ["".join(value for _, value in content.get_line(i)) for i in range(content.line_count)]

    def test_overlapping_calls_and_eviction(self):
        log = Transcript(None)
        view = ToolView()
        with patch.object(ui, "console", log):
            a = view.begin("bash", {}, "worker", "first")
            b = view.begin("search", {"query": "x"}, "", "search")
            view.end(b, "second")
            view.end(a, "exit=0\none")
            log.expanded = True
            text = "\n".join(self.render(log))
            for part in ("#1", "first", "one", "[worker]", "second", "query"):
                self.assertIn(part, text)
            for n in range(log.blocks.maxlen + 1):
                log.print(ui.Text(str(n)))
            self.assertEqual(len(log.blocks), log.blocks.maxlen)
            view.clear()
            self.assertFalse(log.blocks)

    def test_narrow_and_untrusted_output(self):
        log = Transcript(None)
        with patch.object(ui, "console", log):
            view = ToolView()
            item = view.begin("bash", {}, "", "命令" * 20)
            view.end(item, "exit=0\n\x1b[31m红色\x1b[0m\x07\n" + "测试" * 50)
            log.expanded = True
            for width in (24, 40, 82):
                rows = self.render(log, width)
                self.assertIn("红色", "".join(rows))
                self.assertNotRegex("".join(rows), re.compile(r"[\x07\x1b]"))
                self.assertTrue(all(cell_len(row) <= width for row in rows))

    def test_live_and_finished_preview(self):
        stream = ui.Stream()
        log = Transcript(stream)
        with patch.object(ui, "console", log):
            ui.user("[Paste]", "完整粘贴")
            stream.reasoning("开头\n" + "中间" * 60)
            stream.reasoning("最新内容")
            rows = [line for line in self.render(log, 32) if line.strip()]
            self.assertIn("最新内容", rows[-1])
            self.assertNotIn("开头", str(rows))
            log.expanded = True
            for _ in range(2):
                text = "".join(self.render(log, 32))
                for part in ("开头", "最新内容", "完整粘贴"):
                    self.assertIn(part, text)
                stream.end()

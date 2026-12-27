import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from sevolo import commands, ui


class MemoryStatsTest(unittest.TestCase):
    def run_stats(self, topics, plan_mode=False):
        with tempfile.TemporaryDirectory() as cwd:
            agent = SimpleNamespace(cwd=cwd, plan_mode=plan_mode, config={}, pending_lesson=None)
            with mock.patch.object(commands.memory, "topics", return_value=iter(topics)) as patched, \
                    mock.patch.object(ui, "plain") as plain, \
                    mock.patch.object(ui, "info") as info, \
                    mock.patch.object(ui, "error") as error, \
                    mock.patch.object(commands.memory, "save") as save, \
                    mock.patch.object(commands.memory, "forget") as forget:
                commands.cmd_memory(agent, "stats")
            patched.assert_called_once_with(cwd)
            save.assert_not_called()
            forget.assert_not_called()
            info.assert_not_called()
            error.assert_not_called()
            return plain.call_args_list

    def test_counts_by_scope(self):
        calls = self.run_stats([("project", "a"), ("project", "b"), ("global", "c")])
        self.assertEqual([c.args[0] for c in calls], ["项目 2 · 全局 1"])

    def test_zero_topics(self):
        calls = self.run_stats([])
        self.assertEqual([c.args[0] for c in calls], ["项目 0 · 全局 0"])

    def test_available_in_plan_mode(self):
        calls = self.run_stats([("project", "x"), ("global", "y"), ("global", "z")], plan_mode=True)
        self.assertEqual([c.args[0] for c in calls], ["项目 1 · 全局 2"])


if __name__ == "__main__":
    unittest.main()

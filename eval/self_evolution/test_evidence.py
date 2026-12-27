import json
import unittest

from experiment import tested


class EvidenceTest(unittest.TestCase):
    def test_quoted_command(self):
        command = "python3 -m unittest discover -s tests -p 'test_memory_stats.py' -v"
        call = {"id": "a", "function": {"name": "bash", "arguments": json.dumps({"command": command})}}
        result = {"tool_call_id": "a", "content": "exit=0\nRan 1 test in 0.1s\n\nOK\n"}
        self.assertTrue(tested([{"tool_calls": [call]}, result]))
        for change in ({"tool_call_id": "b"}, {"content": "exit=0\nRan 0 tests in 0.1s\n\nOK\n"},
                       {"content": "exit=1\nRan 1 test in 0.1s\n\nFAILED\n"}):
            self.assertFalse(tested([{"tool_calls": [call]}, result | change]))

    def test_context_budget(self):
        from experiment import trim_history
        messages = [{"role": role, "content": "x" * 3000}
                    for role in ("system", "user", "assistant", "tool", "assistant", "tool")]
        trim_history(messages)
        self.assertLess(len(messages[3]["content"]), 550)
        for i in (0, 1, 2, 4, 5):
            self.assertEqual(messages[i]["content"], "x" * 3000)

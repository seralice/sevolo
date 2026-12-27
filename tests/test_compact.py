import os
import tempfile
from pathlib import Path
from sevolo.extensions import compact as compact_module
import runpy
import unittest
from unittest.mock import Mock, patch


class CompactTests(unittest.TestCase):
    def test_threshold(self):
        for override, limit in [(None, 272_000), ("32000", 32_000)]:
            with self.subTest(override=override), patch.dict(os.environ):
                if override is None:
                    os.environ.pop("SEVOLO_MAX_CONTEXT", None)
                else:
                    os.environ["SEVOLO_MAX_CONTEXT"] = override
                module = runpy.run_path(compact_module.__file__)
                agent = Mock(context_tokens=limit, messages=[])
                module["register"](agent)
                compact = agent.on.call_args.args[1]
                # 空历史无需存档或请求模型，只检查是否进入压缩流程。
                with patch.dict(compact.__globals__, find_cut=Mock(return_value=0)):
                    compact(0)
                    compact.__globals__["find_cut"].assert_not_called()
                    agent.context_tokens += 1
                    compact(1)
                    compact.__globals__["find_cut"].assert_called_once()

    def test_archive_does_not_collide_with_input_history(self):
        with tempfile.TemporaryDirectory() as root:
            agent = Mock(cwd=Path(root))
            history = agent.cwd / ".sevolo" / "history"
            history.parent.mkdir()
            history.write_text("draft")
            path = Path(compact_module.archive(agent, []))
            self.assertEqual(path.parent, history.parent / "archives")
            self.assertEqual(history.read_text(), "draft")
            self.assertEqual(path.read_text(), "[]")

    def test_failed_archive_preserves_messages(self):
        messages = [{"role": "user", "content": "test"}] * 10
        agent = Mock(context_tokens=compact_module.MAX_CONTEXT + 1, messages=messages)
        compact_module.register(agent)
        with patch.object(compact_module, "archive", side_effect=OSError), patch.object(compact_module.ui, "error") as error:
            agent.on.call_args.args[1](0)
            error.assert_called_once()
            self.assertIs(agent.messages, messages)
            agent.provider.complete.assert_not_called()

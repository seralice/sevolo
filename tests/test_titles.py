import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sevolo import session, ui
from sevolo.tool_view import Entry


class TitleTests(unittest.TestCase):
    def test_title_persistence_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(session, "SESSIONS_DIR", Path(tmp)):
            for failed in (False, True):
                provider = Mock()
                provider.complete.return_value = {"text": "终端\n标题\x07"}
                if failed:
                    provider.complete.side_effect = OSError
                item = session.create(tmp)
                messages = [{"role": "user", "content": "任务"}]
                item.save(messages)
                with patch.object(session.threading, "Thread") as thread:
                    item.suggest_title(provider, messages[0]["content"])
                    thread.call_args.kwargs["target"]()
                    item.suggest_title(provider, "另一个问题")
                    thread.assert_called_once()
                provider.complete.assert_called_once()
                self.assertFalse(provider.complete.call_args.kwargs["allow_tools"])
                item.save(messages)
                saved = session.load(item.id)
                self.assertEqual(saved.meta["title"], "任务" if failed else "终端 标题")
                self.assertEqual(saved.messages, messages)

    def test_quiet_summaries(self):
        for item in (ui.thinking_line(1, 42, True), Entry(1, "Bash", "echo", 0).finish("exit=0").summary(80)):
            self.assertNotIn("Ctrl+O", ui.to_ansi(item, 80))

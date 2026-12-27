"""Offline broker contract tests. Run with python -m unittest discover -s eval/self_evolution."""
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

import gateway


class GatewayTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, SEVOLO_BASE_URL="https://example.invalid/v1/",
                         SEVOLO_MODEL="test-model", SEVOLO_API_KEY="dummy-secret")
        env.start()
        self.addCleanup(env.stop)

    def test_error_category(self):
        for body, tag in [(b"<html>denied</html>", "html-response"),
                          (b'{"error":{"message":"invalid_api_key dummy-secret"}}', "key"),
                          (b'{"error":"dummy-secret"}', "other-json"), (b"dummy-secret", "non-json")]:
            self.assertEqual(gateway.error_category(body), tag)

    def test_invalid_base(self):
        for invalid in ("http://example.invalid/v1", "https://example.invalid/v1/chat/completions"):
            with patch.dict(os.environ, SEVOLO_BASE_URL=invalid), self.assertRaises(SystemExit):
                gateway.run()

    @patch("gateway.subprocess.Popen")
    @patch("gateway.urllib.request.build_opener")
    def test_isolation_and_request(self, opener, popen):
        events = [{"request": {"messages": [], "model": "ignored", "stream": True}}] * 2
        events.extend({"stage": name} for name in sorted(gateway.STAGES))
        worker = popen.return_value
        worker.stdout = io.BytesIO(b"".join(json.dumps(e).encode() + b"\n" for e in events))
        worker.stdin = io.BytesIO()
        worker.wait.return_value = 0
        reply = Mock()
        reply.read.return_value = b'{"choices":[{"message":{"role":"assistant","content":"ok"}}]}'
        opener.return_value.open.return_value.__enter__.return_value = reply
        with patch("sys.stdout", io.StringIO()):
            gateway.run()
        req = opener.return_value.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer dummy-secret")
        self.assertEqual(json.loads(req.data), dict(model="test-model", stream=False,
                                                    max_tokens=3500, messages=[]))
        self.assertEqual(set(popen.call_args.kwargs["env"]), {"PATH"})
        self.assertIn("--network=none", popen.call_args.args[0])
        self.assertNotIn("dummy-secret", str(popen.call_args))
        self.assertNotIn(b"dummy-secret", worker.stdin.getvalue())

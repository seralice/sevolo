import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sevolo import config, setup


class SetupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / ".sevolo"
        self.file = self.home / "config.json"
        for patcher in (patch.object(config, "HOME_DIR", self.home),
                        patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("SEVOLO_")}, clear=True),
                        patch("sys.stdin.isatty", return_value=True),
                        patch("sys.stderr.isatty", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, saved):
        self.home.mkdir(exist_ok=True)
        self.file.write_text(json.dumps(saved), encoding="utf-8")

    def run_wizard(self, answers, key="test-secret"):
        out = io.StringIO()
        with patch("builtins.input", side_effect=answers), patch.object(setup, "_hidden_key", return_value=key), redirect_stdout(out):
            # redirect_stdout does not change stdin/stderr tty checks
            effective = setup.wizard()
        self.assertNotIn(key, out.getvalue())
        return effective

    def test_first_setup_session_only_key(self):
        effective = self.run_wizard(["chat", "example-model", "http://localhost:1/v1", "", "y"])
        self.assertEqual(effective["api_key"], "test-secret")
        self.assertNotIn("api_key", config.read_config())
        self.assertNotIn("SEVOLO_API_KEY", os.environ)

    def test_save_secret_explicitly(self):
        effective = self.run_wizard(["responses", "example-model", "", "yes", "yes"])
        self.assertEqual(effective["api_key"], config.read_config()["api_key"])
        if os.name != "nt":
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_preserve_existing_and_unknown_fields(self):
        saved = {"api": "chat", "model": "existing", "api_key": "old-key", "mcp_servers": {"x": {}}}
        self.write(saved)
        effective = self.run_wizard(["", "", "", "", "yes"])
        self.assertEqual(effective["api_key"], "old-key")
        self.assertEqual(config.read_config()["mcp_servers"], saved["mcp_servers"])
        self.assertEqual(config.read_config()["model"], "existing")

    def test_setup_keeps_swarm_budget_and_role_limits(self):
        roles = {"explorer": {"model": "light", "max_turns": 7}}
        self.write({"model": "existing", "api_key": "old-key", "swarm_roles": roles,
                    "swarm_max_tokens": 3_000_000, "compress_tool_history": True})
        result = self.run_wizard(["", "", "", "", "y"])
        for cfg in (result, config.load_config()):
            self.assertEqual(cfg["swarm_roles"], roles)
            self.assertEqual(cfg["swarm_max_tokens"], 3_000_000)
            self.assertTrue(cfg["compress_tool_history"])

    def test_environment_overrides_are_not_written(self):
        self.write({"api": "chat", "model": "stored-model", "custom": True})
        with patch.dict(os.environ, SEVOLO_API="responses", SEVOLO_MODEL="env-model",
                        SEVOLO_BASE_URL="https://example.com/v1", SEVOLO_API_KEY="env-key"):
            with patch.object(setup, "_hidden_key", side_effect=AssertionError("must not ask for key")):
                with patch("builtins.input", side_effect=["yes"]):
                    effective = setup.wizard()
        self.assertEqual(effective["api_key"], "env-key")
        self.assertEqual(config.read_config(), {"api": "chat", "model": "stored-model", "custom": True})

    def test_cancel_preserves_bytes(self):
        self.write({"api_key": "old-key", "custom": {"a": 1}})
        before = self.file.read_bytes()
        self.assertIsNone(self.run_wizard(["", "", "", "", "n"]))
        self.assertEqual(before, self.file.read_bytes())
        with patch("builtins.input", side_effect=KeyboardInterrupt):
            self.assertIsNone(setup.wizard())
        self.assertEqual(before, self.file.read_bytes())

    def test_noninteractive_never_prompts(self):
        with patch("sys.stdin.isatty", return_value=False), patch("builtins.input", side_effect=AssertionError):
            self.assertIsNone(setup.wizard())
        self.assertFalse(self.file.exists())

    def test_invalid_config_not_overwritten(self):
        self.home.mkdir()
        self.file.write_text("[", encoding="utf-8")
        with patch("builtins.input", side_effect=AssertionError):
            self.assertIsNone(setup.wizard())
        self.assertEqual(self.file.read_text(), "[")

    def test_doctor_masks_secret_and_checks_missing_key(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(setup.doctor(), 1)
        self.assertIn("缺少 API key", out.getvalue())
        self.write({"api_key": "test-secret", "base_url": "http://localhost:1/v1"})
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(setup.doctor(), 0)
        self.assertNotIn("test-secret", out.getvalue())
        self.assertIn("已隐藏", out.getvalue())

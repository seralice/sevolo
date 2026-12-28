"""Process-level CLI contracts under an isolated home. Never call a live model."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCE = """def setup(ctx):
    ctx.tool({"name":"echo","description":"echo","parameters":{"type":"object"}},
             lambda args: args['text'])
    ctx.provider("local-demo",lambda req:"ok")
"""


class Management(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pkg = self.root / "source dir" / "demo"
        self.pkg.mkdir(parents=True)
        self.work = self.root / "work"
        self.work.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("SEVOLO_")}
        self.env.update(
            HOME=str(self.root),
            USERPROFILE=str(self.root),
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
            PYTHONUTF8="1",
        )
        self.write("1")

    def write(self, version):
        (self.pkg / "sevolo.json").write_text(json.dumps(dict(name="demo", api=2, version=version)))
        (self.pkg / "plugin.py").write_text(SOURCE)

    def cli(self, *args, success=True, stdin=""):
        p = subprocess.run(
            [sys.executable, "-m", "sevolo", *args, "--json"],
            cwd=self.work,
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=50,
        )
        self.assertEqual(p.returncode == 0, success, p.stdout + p.stderr)
        self.assertNotIn("private-value", p.stdout + p.stderr)
        output = json.loads(p.stdout)
        self.assertEqual(output["ok"], success)
        self.assertEqual(output["schema"], 1)
        return output["result" if success else "error"]

    def test_discovery_and_input_errors(self):
        self.assertIn("install", self.cli("--help")["commands"])
        self.assertEqual(self.cli("install", success=False)["code"], "usage")
        self.assertEqual(self.cli("plugin", "invalid", success=False)["code"], "usage")
        self.assertIn("plugins", self.cli("list"))

    def test_stage_local_and_update_no_execution(self):
        marker = self.work / "ran"
        (self.pkg / "plugin.py").write_text("open('ran','w').close()")
        pkg = self.cli("install", str(self.pkg))
        self.assertEqual(pkg["version"], "1")
        self.assertFalse(pkg["enabled"])
        self.assertEqual(pkg["scope"], "global")
        self.assertEqual(self.cli("install", str(self.pkg))["ref"], pkg["ref"])
        self.write("2")
        latest = self.cli("update", "demo")
        self.assertNotEqual(latest["ref"], pkg["ref"])
        self.assertEqual(self.cli("inspect", latest["ref"])["version"], "2")
        self.assertEqual(len(self.cli("plugin", "versions", "demo")["plugins"]), 2)
        self.assertFalse(marker.exists())

    def test_project_package_does_not_need_global_install(self):
        target = self.work / ".sevolo/packages/demo"
        target.parent.mkdir(parents=True)
        self.pkg.rename(target)
        self.assertEqual(self.cli("list", "demo")["plugins"][0]["scope"], "project")
        self.cli("install", str(target), success=False)
        self.assertFalse(self.cli("versions", "demo")["plugins"][0]["enabled"])

    def test_config_redaction_and_unknown_fields(self):
        cfg = self.root / ".sevolo/config.json"
        cfg.parent.mkdir()
        cfg.write_text(json.dumps(dict(api_key="private-value", mcp_servers={"private-value": {}})))
        self.env["SEVOLO_BASE_URL"] = "https://example.org/private-value"
        self.assertTrue(self.cli("config", "show")["key_configured"])
        self.cli("config", "set", "model", "custom")
        self.assertEqual(json.loads(cfg.read_text())["api_key"], "private-value")
        self.assertEqual(self.cli("config", "show")["model"], "custom")
        self.cli("config", "set", "api_key", "private-value", success=False)
        self.cli("config", "unset", "model")
        self.assertNotIn("model", json.loads(cfg.read_text()))

    def test_safe_mode_blocks_legacy_without_forgetting_approval(self):
        (self.pkg / "sevolo.json").write_text('{"name":"demo","api":1}')
        marker = self.work / "loaded"
        (self.pkg / "plugin.py").write_text(
            "def setup(ctx):\n    from pathlib import Path\n    Path('loaded').touch()"
        )
        ref = self.cli("install", str(self.pkg))["ref"]
        self.cli("enable", ref)
        self.assertTrue(marker.exists())
        marker.unlink()
        self.cli("config", "set", "safe_mode", "true")
        self.assertEqual(self.cli("enable", ref, success=False)["code"], "permission")
        self.assertFalse(marker.exists())
        self.assertTrue(self.cli("inspect", ref)["enabled"])
        self.cli("config", "unset", "safe_mode")
        self.cli("enable", ref)
        self.assertTrue(marker.exists())

    def test_sandbox_lifecycle(self):
        if (
            not os.path.isfile("/usr/bin/bwrap")
            or subprocess.run(
                [
                    "/usr/bin/bwrap",
                    "--unshare-all",
                    "--unshare-user",
                    "--disable-userns",
                    "--ro-bind",
                    "/",
                    "/",
                    "--",
                    "/bin/true",
                ],
                capture_output=True,
            ).returncode
        ):
            self.skipTest("User namespaces unavailable")
        self.assertEqual(self.cli("sandbox")["backend"], "bubblewrap")
        self.cli("config", "set", "safe_mode", "true")
        (self.pkg / "sevolo.json").write_text(
            '{"name":"demo","api":2,"version":"1","permissions":["read:note"]}'
        )
        (self.pkg / "plugin.py").write_text(SOURCE.replace("args['text']", "ctx.request('read:note')"))
        (self.work / "note").write_text("hello")
        original = self.cli("install", str(self.pkg))["ref"]
        self.cli("call", original, "echo", "{}", success=False)
        self.cli("enable", original)
        self.assertEqual(self.cli("tools", original)["tools"][0]["name"], "echo")
        self.assertEqual(self.cli("call", original, "echo", "{}", success=False)["code"], "permission")
        self.cli("grant", original, "read:note")
        self.assertEqual(self.cli("call", original, "echo", "{}")["output"], "hello")
        self.cli("revoke", "demo")
        self.cli("call", original, "echo", "{}", success=False)
        self.write("2")
        updated = self.cli("update", "demo")
        self.assertFalse(updated["enabled"])
        self.assertTrue(self.cli("inspect", original)["enabled"])
        self.cli("enable", updated["ref"])
        self.assertEqual(
            self.cli("call", updated["ref"], "echo", "-", stdin='{"text":"ok"}')["output"], "ok"
        )
        self.cli("call", updated["ref"], "bash", "{}", success=False)
        self.cli("rollback", "demo")
        self.assertTrue(self.cli("inspect", original)["enabled"])
        self.cli("disable", "demo")
        self.cli("call", original, "echo", "{}", success=False)

    def test_invalid_backend_never_executes(self):
        self.env["SEVOLO_SANDBOX"] = "unknown"
        self.cli("sandbox", success=False)

    def test_local_binding(self):
        self.cli("install", str(self.pkg))
        other = self.root / "demo"
        other.mkdir()
        self.pkg = other
        self.write("2")
        self.cli("install", str(other), success=False)
        self.cli("update", "demo", "main", success=False)
        self.assertEqual(len(self.cli("versions", "demo")["plugins"]), 1)

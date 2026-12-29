import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sevolo import plugin_sandbox as sandbox
from sevolo.plugin_access import Broker, _file


class Selection(unittest.TestCase):
    def test_native_default_and_explicit_override(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, "platform", "win32"):
            self.assertEqual(sandbox._backend(), "appcontainer")
            os.environ["SEVOLO_SANDBOX"] = "docker"
            self.assertEqual(sandbox._backend(), "docker")
        with (
            patch.dict(os.environ, SEVOLO_SANDBOX="appcontainer"),
            patch.object(sys, "platform", "linux"),
            self.assertRaises(ValueError),
        ):
            sandbox._backend()


@unittest.skipUnless(sys.platform == "win32", "requires Windows")
class WindowsIsolation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="项目 space ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.secret = self.root / "secret.txt"
        self.secret.write_bytes(b"private")
        env = patch.dict(os.environ, SEVOLO_API_KEY="example-only")
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SEVOLO_SANDBOX", None)

    def test_probe(self):
        self.assertEqual(sandbox.probe(), {"backend": "appcontainer", "project_files": True})

    def test_isolation_and_broker(self):
        source = b"""
def setup(ctx):
    def check(path):
        import os, sys, subprocess
        from pathlib import Path
        denied = []
        for fn in [lambda: Path(path).read_bytes(),
                   lambda: Path('new.txt').write_bytes(b'new'),
                   lambda: subprocess.run([sys.executable, '-c', 'pass'])]:
            try:
                fn()
            except OSError:
                denied.append(True)
            else:
                denied.append(False)
        return [denied, os.getenv('SEVOLO_API_KEY'), ctx.request('read:secret.txt')]
    ctx.tool({'name':'check'}, check)
"""
        pkg = SimpleNamespace(
            files=(("plugin.py", source),), name="probe", digest="a" * 64, permissions=("read:secret.txt",)
        )
        agent = SimpleNamespace(check_cancel=lambda: None, interactive=False, is_worker=False, cwd=self.root)
        broker = Broker(agent, pkg, "tool")

        def run():
            return sandbox.invoke(pkg, (), "tool", "check", str(self.secret), broker=broker)

        with (
            patch("sevolo.plugin_access.granted", return_value=set()),
            self.assertRaises(PermissionError),
        ):
            run()
        with patch("sevolo.plugin_access.granted", return_value=set(pkg.permissions)):
            self.assertEqual(run(), [[True, True, True], None, "private"])

    def test_directory_redirects_links_and_exclusive_create(self):
        (self.root / "sub").mkdir()
        _file(self.root, "sub/new", b"ok")
        self.assertEqual(_file(self.root, "sub/new", None), "ok")
        with self.assertRaises(OSError):
            _file(self.root, "sub/new", b"replacement")
        os.link(self.secret, self.root / "link")
        with self.assertRaises(PermissionError):
            _file(self.root, "link", None)
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", "alias", "sub"], cwd=self.root, check=True)
        for name in ("alias/new", "NUL.txt", "sub/new."):
            with self.assertRaises(PermissionError):
                _file(self.root, name, None)

    def test_fresh_runtime_and_environment_per_call(self):
        source = b"""
def setup(ctx):
    def inspect(_):
        import os, sys
        return [os.getcwd(), sys.executable, sorted(k for k in os.environ if k.endswith('_API_KEY') or k == 'GITHUB_TOKEN')]
    ctx.tool({'name':'inspect'}, inspect)
"""
        pkg = SimpleNamespace(files=(("plugin.py", source),))
        stages = []
        with patch.dict(os.environ, OPENAI_API_KEY="example", ANTHROPIC_API_KEY="example", GITHUB_TOKEN="example"):
            for _ in range(2):
                cwd, exe, secrets = sandbox.invoke(pkg, (), "tool", "inspect")
                self.assertEqual(secrets, [])
                self.assertEqual(Path(cwd), Path(exe).parent)
                self.assertFalse(Path(cwd).exists())
                stages.append(cwd)
        self.assertNotEqual(*stages)

    def test_setup_failures_never_launch(self):
        from sevolo import windows_worker as win

        for operation, result in [("_create_profile", -1), ("_create_job", None), ("_set_job", 0)]:
            with self.subTest(operation=operation), patch.object(win, operation, return_value=result), \
                    patch.object(win, "_launch") as launch, self.assertRaises(ValueError):
                sandbox.probe()
            launch.assert_not_called()

    def test_job_failure_never_runs_plugin(self):
        with (
            patch("sevolo.windows_worker._assign", return_value=0),
            patch("sevolo.windows_worker._resume") as resume,
            self.assertRaisesRegex(ValueError, "AssignProcessToJobObject"),
        ):
            sandbox.probe()
        resume.assert_not_called()

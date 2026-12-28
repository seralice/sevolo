"""Exercise the GitHub transport boundary and real CLI in an isolated user home."""

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from sevolo import config, plugin_store as store, ui
from sevolo.agent import Agent

PLUGIN = b"""from sevolo import providers

class Echo:
    def __init__(self, cfg):
        self.model = cfg["model"]

    def complete(self, system, messages, tools, allow_tools=True):
        return providers.assistant("offline " + self.model, [], providers.make_usage(2, 1))

def setup(ctx):
    ctx.provider("echo", Echo)
    ctx.ui.frontend("example", lambda agent, run_one: print("Example UI"))
    ctx.ui.status(lambda: "healthy")
    ctx.on("version", lambda _: "v1")
"""


class StoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / "repo"
        self.work.mkdir()
        self.home = self.root / "user"
        for stub in (patch.object(config, "HOME_DIR", self.home / ".sevolo"), patch.object(ui, "error")):
            stub.start()
            self.addCleanup(stub.stop)
        self.agent = self.manager()
        self.k = self.agent.kernel

    def manager(self, cwd=None):
        a = Agent(dict(config.DEFAULTS), cwd or self.work, restore_plugins=True, manage_only=True)
        self.addCleanup(a.kernel.close)
        return a

    def release(self, rev="1", source=PLUGIN, package="example", *, repo="demo/hello", update=False):
        sha = rev * 40
        manifest = json.dumps({"name": package, "api": 1, "version": rev + ".0.0"}).encode()

        def download(url):
            base = "https://api.github.com/repos/" + repo
            if url == base + "/commits/v" + rev:
                return {"sha": sha}
            for filename, data in (("plugin.py", source), ("sevolo.json", manifest)):
                if url == f"{base}/contents/{filename}?ref={sha}":
                    return {
                        "path": filename,
                        "size": len(data),
                        "type": "file",
                        "encoding": "base64",
                        "content": base64.b64encode(data).decode(),
                    }
            self.fail(url)

        with patch.object(store, "_get", download):
            if update:
                return store.update("example", "v" + rev)
            return store.install("github:" + repo + "@v" + rev)

    def local(self, name="example", source=PLUGIN, requires=None):
        path = self.work / ".sevolo/packages" / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "sevolo.json").write_text(json.dumps(dict(name=name, api=1, requires=requires or [])))
        (path / "plugin.py").write_bytes(source)
        return self.k.discover()[name][0]

    def enable(self, pkg):
        self.k.enable(pkg.name + "@" + pkg.digest[:16], persist=True)

    def test_install_update_rollback_survive_new_agents(self):
        first = self.release()
        self.assertNotIn("example", self.manager().kernel.plugins)
        self.assertEqual(first, self.release())
        self.enable(first)
        second = self.release("2", PLUGIN.replace(b"v1", b"v2"), update=True)
        self.assertEqual(self.manager().emit("version"), "v1")
        self.assertEqual(second.version, "2.0.0")
        self.enable(second)
        self.assertEqual(self.manager().emit("version"), "v2")
        self.k.rollback("example")
        self.assertEqual(self.manager().emit("version"), "v1")
        self.assertEqual(len(list(store.installed())), 2)
        self.k.disable("example", persist=True)
        self.assertNotIn("example", self.manager().kernel.plugins)

    def test_failed_upgrade_preserves_memory_and_disk(self):
        self.enable(self.release())
        broken = self.release("2", PLUGIN + b"    raise RuntimeError('invalid setup')\n")
        with self.assertRaises(RuntimeError):
            self.enable(broken)
        good = self.release("3", PLUGIN.replace(b"v1", b"v3"))
        with patch.object(store.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.enable(good)
        self.assertEqual(self.agent.emit("version"), "v1")
        self.assertEqual(self.manager().emit("version"), "v1")

    def test_untrusted_download_is_never_executed(self):
        pkg = self.release(source=b"raise SystemExit('not reviewed')\n")
        self.assertEqual(len(list(store.installed())), 1)
        with self.assertRaises(ValueError):
            self.k.enable(pkg.name + "@wrong")
        self.assertNotIn("example", self.manager().kernel.plugins)
        with self.assertRaises(ValueError):
            self.release("2", repo="different/hello")
        with self.assertRaises(SyntaxError):
            self.release("3", source=b"def broken(")
        self.assertEqual(len(list(store.installed())), 1)

    def test_invalid_github_sources_and_names(self):
        with patch.object(store, "_get") as request:
            for source in (
                "http://github.com/a/b",
                "https://github.com.bad/a/b",
                "github:user/../repo",
                "github:a/b@../run",
                "file:///tmp/local",
                "github:name/b?token=x",
                "github:foo/bar@",
                "github:u/b@x#sub",
            ):
                with self.subTest(source=source), self.assertRaises(ValueError):
                    store.install(source)
            request.assert_not_called()
        for name in ("../escape", "swarm", "a/b"):
            with self.assertRaises(ValueError):
                self.release(package=name)
        self.assertFalse((config.HOME_DIR / "installed").exists())

    def test_tampered_install_is_skipped_without_fallback(self):
        pkg = self.release()
        self.enable(pkg)
        (pkg.path / "plugin.py").write_bytes(b"raise AssertionError()")
        self.assertNotIn("example", self.manager().kernel.plugins)
        self.assertFalse(list(store.installed()))
        self.assertNotIn("echo", store.provider_names(self.work))

    def test_project_approval_does_not_travel_with_files(self):
        import shutil

        pkg = self.local()
        self.enable(pkg)
        self.assertIn("echo", self.manager().kernel.providers())
        copy = self.root / "copy"
        shutil.copytree(self.work, copy)
        self.assertNotIn("echo", self.manager(copy).kernel.providers())
        (pkg.path / "plugin.py").write_bytes(PLUGIN + b"# changed")
        self.assertNotIn("echo", self.manager().kernel.providers())

    def test_global_download_and_project_dependencies(self):
        self.enable(self.release())
        self.assertIn("echo", self.manager(self.root).kernel.providers())
        self.enable(self.local("aaa", b"def setup(ctx): pass", ["example"]))
        self.assertIn("aaa", self.manager().kernel.plugins)
        with self.assertRaises(ValueError):
            self.k.disable("example", persist=True)

    def test_builtin_settings_can_be_temporary_or_persistent(self):
        self.k.disable("compact", persist=True)
        self.assertNotIn("compact", self.manager().kernel.plugins)
        self.k.enable("compact")
        self.assertNotIn("compact", self.manager().kernel.plugins)
        self.k.enable("compact", persist=True)
        self.assertIn("compact", self.manager().kernel.plugins)

    def cli(self, *args, api=None, success=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("SEVOLO_")}
        env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            PYTHONUTF8="1",
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
        )
        if api:
            env["SEVOLO_API"] = api
        result = subprocess.run(
            [sys.executable, "-m", "sevolo", *args],
            cwd=self.work,
            env=env,
            text=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=45,
        )
        text = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, success, text)
        return text

    def test_real_cli_enable_keyless_provider_and_disable(self):
        pkg = self.local()
        ref = pkg.name + "@" + pkg.digest[:16]
        self.assertIn(ref, self.cli("plugin", "list"))
        self.assertIn("已启用", self.cli("plugin", "enable", ref))
        self.assertIn("echo", self.cli("doctor", api="echo"))
        self.assertIn("offline gpt-4o-mini", self.cli("hello", api="echo"))
        self.assertIn("已停用", self.cli("plugin", "disable", "example"))
        self.assertIn("不可用", self.cli("hello", api="echo", success=False))

    def test_subdirectory_uses_resolved_commit_and_no_credentials(self):
        sha = "b" * 40
        responses = []

        def respond(data):
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(data).encode()
            return response

        responses.append(respond({"sha": sha}))
        for name, data in (("sevolo.json", b'{"api":1,"name":"example"}'), ("plugin.py", PLUGIN)):
            responses.append(
                respond(
                    {
                        "path": "demo/addons/" + name,
                        "encoding": "base64",
                        "type": "file",
                        "content": base64.b64encode(data).decode(),
                        "size": len(data),
                    }
                )
            )
        with patch.object(store, "build_opener") as opener:
            fetch = opener.return_value.open
            fetch.side_effect = responses
            pkg = store.install("https://github.com/org/repo/demo/addons@feat/test")
            requests = [c.args[0] for c in fetch.call_args_list]
        self.assertEqual(requests[0].full_url, "https://api.github.com/repos/org/repo/commits/feat%2Ftest")
        for request in requests:
            self.assertFalse(request.has_header("Authorization"))
        self.assertTrue(
            all(
                "/contents/demo/addons/" in r.full_url and r.full_url.endswith("?ref=" + sha)
                for r in requests[1:]
            )
        )
        self.assertEqual(pkg.source, PLUGIN)

    def test_disabled_dependency_remains_protected_in_offline_cli(self):
        self.enable(self.release())
        self.enable(self.local("addon", b"def setup(ctx): pass", ["example"]))
        self.assertIn("addon", self.cli("plugin", "disable", "example", success=False))
        self.assertIn("example", self.manager().kernel.plugins)

    def test_ref_mismatch_and_oversized_download(self):
        with patch.object(store, "_get", return_value={"sha": "b" * 40}):
            with self.assertRaisesRegex(ValueError, "提交"):
                store.install("github:demo/hello@" + "a" * 40)
        with patch.object(store, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"x" * (
                2 * store.MAX_FILE + 1
            )
            with self.assertRaisesRegex(ValueError, "过大"):
                store.install("github:demo/hello")

    def test_changed_project_package_needs_new_approval(self):
        first = self.local()
        self.enable(first)
        changed = self.local(source=PLUGIN + b"# reviewed update")
        self.assertNotIn("example", self.manager().kernel.plugins)
        with self.assertRaises(ValueError):
            self.enable(first)
        self.enable(changed)
        self.assertIn("example", self.manager().kernel.plugins)

    def test_remove_only_unused_downloads(self):
        pkg = self.release()
        ref = pkg.name + "@" + pkg.digest[:16]
        self.enable(pkg)
        with self.assertRaises(ValueError):
            store.remove(self.work, ref, {})
        self.enable(self.release("2", PLUGIN + b"# next"))
        with self.assertRaisesRegex(ValueError, "回滚"):
            store.remove(self.work, ref, {})
        self.enable(self.release("3", PLUGIN + b"# latest"))
        store.remove(self.work, ref, self.k.sources)
        self.assertFalse(pkg.path.exists())
        self.assertEqual(len(list(store.installed())), 2)
        self.k.rollback("example")
        self.assertEqual(self.k.sources["example"].version, "2.0.0")

    def test_list_shows_temporary_enablement_and_persisted_default(self):
        from sevolo import plugin_cli

        self.k.disable("swarm", persist=True)
        self.k.enable("swarm")
        with patch.object(ui, "plain") as display:
            plugin_cli.show(self.k, "swarm")
            display.assert_called_once_with("swarm · 内置 · 已启用 · 下次停用")
        self.assertIn("swarm · 内置 · 已停用", self.cli("plugin", "list"))
        self.k.enable("swarm", persist=True)
        self.k.disable("swarm")
        with patch.object(ui, "plain") as display:
            plugin_cli.show(self.k, "swarm")
            display.assert_called_once_with("swarm · 内置 · 已停用 · 下次启用")

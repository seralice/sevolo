"""Regression tests use isolated packages and local wheel fixtures."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from sevolo import config, plugin_store as store, ui
from sevolo.agent import Agent
from sevolo.kernel import LocalPackage

ENTRY = b"""from .sub.helper import message
def setup(ctx):
    ctx.tool({"name":"greet", "description":"Greet", "parameters":{"type":"object"}}, message)
    ctx.command("greet", lambda arg: message({"name": arg}), "test")
    ctx.ui.badge(lambda: "demo")
"""
FILES = {
    "src/main.py": ENTRY,
    "src/sub/helper.py": b"""from pathlib import Path
def message(args):
    return (Path(__file__).parent / 'message.txt').read_text() + args['name']
""",
    "src/sub/message.txt": b"Hello ",
}


class Packages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "workspace"
        self.folder = self.work / ".sevolo/packages/demo"
        self.folder.mkdir(parents=True)
        for mock in (patch.object(config, "HOME_DIR", self.root / "home"), patch.object(ui, "error")):
            mock.start()
            self.addCleanup(mock.stop)
        self.agent = self.manager()

    def manager(self):
        agent = Agent(dict(config.DEFAULTS), self.work, manage_only=True, restore_plugins=True)
        self.addCleanup(agent.kernel.close)
        return agent

    def package(self, files=FILES, **settings):
        entry = next(iter(files))
        data = dict(name="demo", api=2, entry=entry, files=list(files)[1:])
        data.update(settings)
        for name, raw in files.items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        (self.folder / "sevolo.json").write_text(json.dumps(data))
        return LocalPackage.read(self.folder)

    def test_all_declared_bytes_are_pinned(self):
        old = self.package()
        self.assertEqual(old.digest, LocalPackage.read(self.folder).digest)
        (self.folder / "src/sub/message.txt").write_bytes(b"Changed")
        self.assertNotEqual(old.digest, LocalPackage.read(self.folder).digest)
        with self.assertRaises(ValueError):
            self.agent.kernel.enable("demo@" + old.digest[:16])

    def test_invalid_paths(self):
        for name in [
            "../other",
            "/abs",
            "a//b",
            "a/./b",
            "a\\b",
            "origin.json",
            "sevolo.json",
            "x%2ff",
            "src/main.py",
            "Src/Main.py",
            "d:evil",
            "a.pyc",
            "dev/NUL",
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.package_list([name])

    def package_list(self, paths):
        self.package()
        data = json.loads((self.folder / "sevolo.json").read_text())
        data["files"] = paths
        (self.folder / "sevolo.json").write_text(json.dumps(data))
        return LocalPackage.read(self.folder)

    def test_parent_symlink_rejected(self):
        self.package()
        (self.folder / "src/sub").rename(self.root / "other")
        (self.folder / "src/sub").symlink_to(self.root / "other", target_is_directory=True)
        with self.assertRaises(ValueError):
            LocalPackage.read(self.folder)

    def test_install_and_remove(self):
        self.package()
        data = dict(FILES, **{"sevolo.json": (self.folder / "sevolo.json").read_bytes()})
        with (
            patch.object(store, "_get", return_value={"sha": "1" * 40}),
            patch.object(
                store, "_fetch_file", side_effect=lambda base, sha, name: data[name.removeprefix("demo/")]
            ) as fetch,
        ):
            pkg = store.install("github:owner/repo/demo@main")
        self.assertEqual(len(fetch.call_args_list), len(data))
        self.assertTrue(all(call.args[1] == "1" * 40 for call in fetch.call_args_list))
        self.assertEqual(pkg.digest, LocalPackage.read(self.folder).digest)
        ref = "demo@" + pkg.digest[:16]
        extra = pkg.path / "src/extra"
        extra.touch()
        with self.assertRaises(ValueError):
            store.remove(self.work, ref, {})
        extra.unlink()
        store.remove(self.work, ref, {})
        self.assertFalse(pkg.path.exists())

    def test_plugin_pins_and_no_downgrade(self):
        from sevolo import plugin_sandbox

        for override in ({"sandbox": False}, {"api": 1}, {"requires": ["demo"]}, {"requires": ["x", "x"]}):
            with self.assertRaises(ValueError):
                self.package(**override)
        other = self.folder.parent / "base"
        other.mkdir()
        (other / "plugin.py").write_text("def setup(ctx): pass")
        (other / "sevolo.json").write_text('{"name":"base","api":1,"version":"2"}')
        self.enable(LocalPackage.read(other))
        with patch.object(plugin_sandbox, "register") as register:
            with self.assertRaisesRegex(ValueError, "base==1"):
                self.enable(self.package(requires=["base==1"]))
            register.assert_not_called()
            self.enable(self.package(requires=["base==2"]))
            register.assert_called_once()
            with self.assertRaises(ValueError):
                self.agent.kernel.disable("base")

    def enable(self, pkg):
        self.agent.kernel.enable(pkg.name + "@" + pkg.digest[:16], persist=True)

    def test_no_fallback_without_isolation(self):
        with (
            patch("sevolo.plugin_sandbox._backend", return_value="bubblewrap"),
            patch("sevolo.plugin_sandbox.BWRAP", self.root / "missing"),
            patch("sevolo.kernel._execute") as run,
        ):
            with self.assertRaisesRegex(ValueError, "沙箱"):
                self.enable(self.package())
            run.assert_not_called()
        self.assertFalse(store.records(self.work))

    def test_invalid_lock(self):
        for name in (
            "../a.whl",
            "base-1-cp311-cp311-any.whl",
            "base-1-py3-none-linux_x86_64.whl",
            "base==1",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.package(dependencies={name: "0" * 64})
        with self.assertRaises(ValueError):
            self.package(dependencies={"base-1-py3-none-any.whl": "x"})

    def wheel(self, name, needs=""):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as f:
            f.writestr(
                name + "-1.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: {name}\nVersion: 1\n{needs}\n",
            )
            f.writestr(name + ".py", "label='isolated'")
        raw = buffer.getvalue()
        filename = name + "-1-py3-none-any.whl"
        (self.root / filename).write_bytes(raw)
        return {filename: hashlib.sha256(raw).hexdigest()}

    def test_docker_requires_local_image_and_keeps_host_private(self):
        from unittest.mock import Mock
        from sevolo import docker_worker as docker

        stage = self.root / "stage"
        (stage / "app").mkdir(parents=True)
        (stage / "wheels").mkdir()
        with patch.dict("os.environ", SEVOLO_API_KEY="secret", DOCKER_HOST="tcp://remote:1234"), \
                patch.object(docker.shutil, "which", return_value="/bin/docker"), \
                patch.object(docker.subprocess, "Popen") as start, patch.object(docker, "_connect"):
            start.return_value.returncode = 0
            with docker.worker(stage, Mock()):
                pass
        cmd = start.call_args.args[0]
        self.assertIn(docker.IMAGE, cmd)
        for flag in ("--pull=never", "--network=none", "--cap-drop=ALL", "--read-only", "--user=65534:65534"):
            self.assertIn(flag, cmd)
        env = start.call_args.kwargs["env"]
        self.assertNotIn("SEVOLO_API_KEY", env)
        self.assertNotIn("DOCKER_HOST", env)
        mounts = [arg for arg in cmd if arg.startswith("type=bind")]
        self.assertEqual(len(mounts), 3)
        for mount in mounts:
            self.assertIn(f"src={stage}", mount)
            self.assertTrue(mount.endswith(",readonly"))

    def test_docker_checks_guest_dependency_markers(self):
        from sevolo import plugin_deps as deps

        with patch.dict("os.environ", SEVOLO_SANDBOX="docker"):
            lock = self.wheel("samplelib", 'Requires-Python: ==3.12.*\nRequires-Dist: mydep; python_version == "3.12"')
            with self.assertRaisesRegex(ValueError, "mydep"):
                deps.load(self.package(dependencies=lock), prepare=True, directory=self.root)
            lock = self.wheel("samplelib", "Requires-Python: >=3.13")
            with self.assertRaisesRegex(ValueError, "Python"):
                deps.load(self.package(dependencies=lock), prepare=True, directory=self.root)

    def test_transitive_and_tampered_dependencies(self):
        from sevolo import plugin_deps as deps

        lib = self.wheel("samplelib", "Requires-Dist: mydep>=1")
        dep = self.wheel("mydep")
        with self.assertRaisesRegex(ValueError, "mydep"):
            deps.load(self.package(dependencies=lib), prepare=True, directory=self.root)
        with self.assertRaisesRegex(ValueError, "mydep"):
            deps.load(
                self.package(dependencies={**self.wheel("conflict", "Requires-Dist: mydep>=2"), **dep}),
                prepare=True,
                directory=self.root,
            )
        self.assertFalse((config.HOME_DIR / "wheels").exists())
        pkg = self.package(dependencies={**lib, **dep})
        with patch.object(deps, "_download") as network:
            with self.assertRaisesRegex(ValueError, "deps"):
                deps.load(pkg)
            self.assertEqual(len(deps.load(pkg, prepare=True, directory=self.root)), 2)
            self.assertEqual(len(deps.load(pkg)), 2)
            network.assert_not_called()
        next((config.HOME_DIR / "wheels").glob("*.whl")).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "摘要"):
            deps.load(pkg)

    def test_download_and_pin_verification(self):
        from sevolo import plugin_deps as deps

        lock = self.wheel("sample")
        pkg = self.package(dependencies=lock)
        filename, digest = next(iter(lock.items()))
        url = "https://files.pythonhosted.org/packages/aa/" + filename
        index = json.dumps(
            {"urls": [{"url": url, "digests": {"sha256": digest}, "filename": filename}]}
        ).encode()
        with patch.object(deps, "_download", side_effect=[index, b"tampered"]):
            with self.assertRaisesRegex(ValueError, "SHA256"):
                deps.load(pkg, prepare=True)
        with patch.object(
            deps, "_download", side_effect=[index, (self.root / filename).read_bytes()]
        ) as download:
            deps.load(pkg, prepare=True)
            download.assert_called_with(url)
        self.assertEqual(len(deps.load(pkg)), 1)

    def need_sandbox(self):
        if not Path("/usr/bin/bwrap").is_file():
            self.skipTest("Bubblewrap unavailable")
        probe = subprocess.run(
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
        )
        if probe.returncode:
            self.skipTest("User namespaces unavailable")

    def test_imports_data_widgets_and_immutable_session(self):
        from sevolo import commands

        self.need_sandbox()
        self.enable(self.package())
        a = self.manager()
        self.assertIn("demo", a.kernel.render("badge"))
        with patch.object(ui, "plain") as display:
            commands.run_command(a, "/greet World")
            display.assert_called_once_with("Hello World")
        call = {"name": "greet", "args": {"name": "Sevolo"}}
        (self.folder / "src/sub/message.txt").write_text("tamper")
        self.assertEqual(a.dispatch(call), "Hello Sevolo")
        self.assertNotIn("demo", self.manager().kernel.plugins)
        a.plan_mode = True
        self.assertNotIn("greet", a.kernel.tools())
        a.kernel.disable("demo")
        self.assertNotIn("demo", a.kernel.render("badge"))

    def test_isolated_wheel_import(self):
        import sys
        from sevolo import plugin_cli

        self.need_sandbox()
        lock = self.wheel("isolatedlib")
        pkg = self.package(
            {
                "plugin.py": b"""import isolatedlib
def setup(ctx):
    ctx.ui.badge(lambda: isolatedlib.label)
"""
            },
            dependencies=lock,
        )
        plugin_cli.operate(self.agent.kernel, "deps", ["demo@" + pkg.digest[:16], str(self.root)])
        self.enable(pkg)
        self.assertIn("isolated", self.manager().kernel.render("badge"))
        self.assertNotIn("isolatedlib", sys.modules)

    def test_sandbox_denies_host_access(self):
        import os

        self.need_sandbox()
        secret = self.work / "hidden"
        secret.write_text("private")
        source = b"""import os, socket
from pathlib import Path

def probe(args):
    denied=[]
    for op in (lambda: Path(args['file']).read_bytes(), lambda: Path(__file__).write_text("bad"),
               lambda: socket.socket(), lambda: os.fork(), lambda: Path("/proc/1/environ").read_bytes()):
        try:
            op()
        except OSError:
            denied.append(True)
    return str((len(denied),os.getenv("SEVOLO_API_KEY"),Path("/workspace").exists(),Path("/app/bundle/unlisted").exists()))

def setup(ctx):
    ctx.tool({"name":"probe","description":"probe","parameters":{"type":"object"}},probe)
"""
        (self.folder / "unlisted").write_text("private")
        with patch.dict(os.environ, SEVOLO_API_KEY="fake-value"):
            self.enable(self.package({"plugin.py": source}))
            result = self.agent.dispatch({"name": "probe", "args": {"file": str(secret)}})
        self.assertEqual(result, "(5, None, False, False)")

    def test_timeout_crash_and_output_limit(self):
        from sevolo import plugin_sandbox

        self.need_sandbox()
        pkg = self.package(
            {
                "plugin.py": b"""import os, time
def run(args):
    if args["op"]=="wait": time.sleep(20)
    if args["op"]=="crash": os._exit(17)
    if args["op"]=="large": return "x"*300000
    return "ready"
def setup(ctx):
    ctx.tool({"name":"probe","description":"test","parameters":{"type":"object"}},run)
"""
            }
        )
        self.enable(pkg)

        def call(op):
            return self.agent.dispatch({"name": "probe", "args": {"op": op}})

        with patch.object(plugin_sandbox, "TIMEOUT", 0.5):
            with self.assertRaisesRegex(ValueError, "超时"):
                call("wait")
        for op in ("crash", "large"):
            with self.assertRaisesRegex(ValueError, "沙箱"):
                call(op)
        self.assertEqual(call("ok"), "ready")

    def test_failed_upgrade_and_unavailable_sandbox_restore(self):
        self.need_sandbox()
        old = self.package()
        self.enable(old)
        with self.assertRaisesRegex(ValueError, "沙箱"):
            self.enable(self.package({"plugin.py": b"raise SystemExit(3)"}))
        self.assertEqual(self.agent.kernel.sources["demo"], old)
        self.package()
        with patch("sevolo.plugin_sandbox.BWRAP", self.root / "missing"):
            self.assertNotIn("demo", self.manager().kernel.plugins)
        self.assertIn("demo", self.manager().kernel.plugins)

    def test_agent_writes_then_calls_reviewed_bundle(self):
        from unittest.mock import Mock
        from sevolo import providers

        self.need_sandbox()
        agent = self.agent
        agent.provider = Mock()
        agent.max_steps = 4

        def reply(text, calls=()):
            return providers.assistant(text, list(calls), providers.make_usage(3, 1))

        manifest = {"api": 2, "name": "demo", "entry": "src/main.py", "files": list(FILES)[1:]}
        files = dict(FILES, **{"sevolo.json": json.dumps(manifest).encode()})
        writes = [
            {
                "name": "write",
                "id": name,
                "args": {"path": ".sevolo/packages/demo/" + name, "content": raw.decode()},
            }
            for name, raw in files.items()
        ]
        writes.insert(
            0,
            {"name": "bash", "id": "mkdir", "args": {"command": "mkdir -p .sevolo/packages/demo/src/sub"}},
        )
        agent.provider.complete.side_effect = [
            reply("", writes),
            reply("ready"),
            reply("", [{"id": "g1", "name": "greet", "args": {"name": "Sevolo"}}]),
            reply("done"),
        ]
        with patch("sevolo.ui.confirm", return_value=True) as confirm:
            self.assertEqual(agent.run_task("write package"), "ready")
            confirm.assert_called_once()
        self.assertNotIn("greet", agent.kernel.tools())
        self.enable(LocalPackage.read(self.folder))
        self.assertEqual(agent.run_task("use package"), "done")
        self.assertEqual(agent.messages[-2]["tool_call_id"], "g1")
        self.assertEqual(agent.messages[-2]["content"], "Hello Sevolo")

    def test_package_init_entry(self):
        self.need_sandbox()
        pkg = self.package(
            {
                "lib/__init__.py": b"from .tools import setup",
                "lib/tools.py": b"def setup(ctx): ctx.ui.status(lambda: 'lib')",
            }
        )
        self.enable(pkg)
        self.assertIn("lib", self.agent.kernel.render("status"))

    def test_duplicate_api_field_rejected(self):
        (self.folder / "sevolo.json").write_text('{"name":"demo","api":2,"api":1}')
        (self.folder / "plugin.py").write_text("def setup(ctx): pass")
        with self.assertRaisesRegex(ValueError, "重复"):
            LocalPackage.read(self.folder)

    def test_size_and_count_limits(self):
        from sevolo import bundle

        with self.assertRaises(ValueError):
            self.package_list([f"part{n}" for n in range(64)])
        with patch.object(bundle, "MAX_PACKAGE", 250), self.assertRaisesRegex(ValueError, "过大"):
            self.package()
        with self.assertRaisesRegex(ValueError, "过大"):
            self.package({"plugin.py": b"#" * (bundle.MAX_FILE + 1)})

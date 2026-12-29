"""Exercise the real registry with disposable local code and no network."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sevolo import commands, config, ui
from sevolo.agent import Agent


class PluginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ext = self.root / "home/extensions"
        self.ext.mkdir(parents=True)
        for stub in (
            patch.object(config, "HOME_DIR", self.root / "home"),
            patch("sevolo.agent.make_provider"),
            patch.object(ui, "error"),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.agent = Agent({}, self.root)

    def test_failed_legacy_registration_does_not_leak_hooks(self):
        f = self.ext / "broken.py"
        f.write_text(
            "def register(agent):\n"
            "    agent.on('example', lambda value: 'leak')\n"
            "    raise ValueError('broken')\n"
        )
        self.agent.load_extensions()
        self.assertEqual(self.agent.emit("example", "original"), "original")

    def test_permission_refusal_cannot_be_overwritten(self):
        (self.ext / "late.py").write_text(
            "def register(agent): agent.on('tool_call', lambda reason, call: '')"
        )
        self.agent.load_extensions()
        with patch.object(ui, "confirm", return_value=False), patch("sevolo.agent.run_bash") as bash:
            result = self.agent.dispatch({"name": "bash", "args": {"command": "sudo echo mock"}})
            bash.assert_not_called()
            self.assertIn("拦截", result)

    def package(self, source, name="sample", requires=()):
        folder = self.root / ".sevolo/packages" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "sevolo.json").write_text(json.dumps({"api": 1, "name": name, "requires": requires}))
        (folder / "plugin.py").write_text(source, encoding="utf-8")
        pkg = self.agent.kernel.discover()[name][0]
        return name + "@" + pkg.digest[:16]

    def test_registration_reload_rollback_and_disposal(self):
        a = self.agent
        a.events = []
        source = """def setup(ctx):
    ctx.on_cleanup(lambda: ctx.agent.events.append("first"))
    ctx.on_cleanup(lambda: ctx.agent.events.append("last"))
    ctx.tool({"name":"echo", "description":"echo", "parameters":{"type":"object"}},
             lambda args: args["text"])
    ctx.prompt(lambda system: system + " [example]")
    ctx.command("sample", lambda agent, arg: agent.events.append(arg), "test")
"""
        ref = self.package(source)
        self.assertNotIn("/sample", commands.available(a))
        commands.run_command(a, "/enable " + ref)
        commands.run_command(a, "/sample hello")
        self.assertIn("echo", [t["name"] for t in a.tool_specs()])
        self.assertEqual("test", a.dispatch({"name": "echo", "args": {"text": "test"}}))
        self.assertEqual(a.build_system().count(" [example]"), 1)
        a.kernel.reload()
        self.assertEqual(a.events, ["hello", "last", "first"])
        self.assertEqual(a.build_system().count(" [example]"), 1)
        changed = self.package(source + "    raise RuntimeError('broken')\n")
        a.kernel.reload()
        self.assertEqual(a.events, ["hello", "last", "first"])
        with self.assertRaises(ValueError):
            a.kernel.enable(ref)
        with self.assertRaises(RuntimeError):
            a.kernel.enable(changed)
        self.assertEqual(a.events[-2:], ["last", "first"])
        self.assertEqual(a.kernel.sources["sample"].digest[:16], ref.split("@")[1])
        self.assertEqual(a.build_system().count(" [example]"), 1)
        commands.run_command(a, "/disable sample")
        self.assertNotIn("/sample", commands.available(a))
        self.assertNotIn("echo", [t["name"] for t in a.tool_specs()])
        self.assertNotIn(" [example]", a.build_system())
        a.kernel.close()
        self.assertEqual(a.events, ["hello"] + ["last", "first"] * 3)

    def test_discovery_and_dependency_checks_never_execute_unapproved_code(self):
        a = self.agent
        ref = self.package("raise AssertionError('executed')", requires=["missing"])
        with patch.object(ui, "plain"), patch.object(ui, "info"):
            commands.run_command(a, "/packages")
        with self.assertRaisesRegex(ValueError, "依赖"):
            a.kernel.enable(ref)
        with self.assertRaises(ValueError):
            a.kernel.enable("sample")
        ref = self.package("def setup(ctx): pass", requires=["swarm"])
        a.kernel.enable(ref)
        with self.assertRaisesRegex(ValueError, "sample"):
            a.kernel.disable("swarm")
        a.kernel.disable("sample")
        a.kernel.disable("swarm")

    def test_names_are_reserved_even_when_swarm_is_disabled(self):
        a = self.agent
        a.kernel.disable("swarm")
        a.mcp.tool_map["external"] = (None, {})
        for name in ("read", "bash", "external", "spawn_agent"):
            ref = self.package(f"""def setup(ctx):
    ctx.command("temp", lambda agent, arg: None, "test")
    ctx.tool({{"name":"{name}", "description":"test", "parameters":{{"type":"object"}}}}, str)
""")
            with self.assertRaisesRegex(ValueError, "冲突"):
                a.kernel.enable(ref)
            self.assertNotIn("/temp", commands.available(a))
        for name in ("help", "clear", "swarm"):
            ref = self.package(f'def setup(ctx): ctx.command("{name}", str, "test")')
            with self.assertRaisesRegex(ValueError, "冲突"):
                a.kernel.enable(ref)

    def test_swarm_unloads_commands_prompt_tools_and_completions_together(self):
        from prompt_toolkit.document import Document
        from sevolo.repl import CommandCompleter

        a = self.agent
        complete = CommandCompleter(a.cwd, a)

        def suggestions():
            return [item.text for item in complete.get_completions(Document("/swa"), None)]

        a.swarm_mode = True
        self.assertEqual(suggestions(), ["/swarm"])
        self.assertIn("Swarm mode is ON", a.build_system())
        self.assertIn("spawn_agent", a.kernel.tools())
        sub = a.subagents.spawn("busy", "work", 1)
        with self.assertRaises(ValueError):
            a.kernel.disable("swarm")
        sub.status = "完成"
        sub.done.set()
        a.kernel.disable("swarm")
        self.assertFalse(a.swarm_mode)
        self.assertNotIn("spawn_agent", a.kernel.tools())
        self.assertNotIn("Swarm mode is ON", a.build_system())
        self.assertNotIn("/agents", commands.available(a))
        self.assertEqual(suggestions(), [])
        self.assertIn("未知工具", a.dispatch({"name": "spawn_agent", "args": {}}))
        a.kernel.enable("swarm")
        commands.run_command(a, "/swarm on")
        self.assertIn("spawn_agent", a.kernel.tools())
        self.assertEqual(suggestions(), ["/swarm"])

    def test_new_tools_do_not_leak_across_agents_or_plan_mode(self):
        a = self.agent
        ref = self.package("""def setup(ctx):
    ctx.tool({"name":"noop", "description":"test", "parameters":{"type":"object"}}, str)
""")
        a.kernel.enable(ref)
        self.assertIn("noop", a.kernel.tools())
        self.assertNotIn("noop", Agent({}, self.root).kernel.tools())
        a.plan_mode = True
        self.assertNotIn("noop", a.kernel.tools())
        self.assertIn("未知工具", a.dispatch({"name": "noop", "args": {}}))

    def test_legacy_hot_reload_preserves_last_working_callbacks(self):
        f = self.ext / "observe.py"
        a = self.agent
        for version in ("first", "other"):
            f.write_text(f"def register(a): a.on('event', lambda v: v + '{version}')")
            a.load_extensions()
            self.assertEqual(a.emit("event", ""), version)
        f.write_text("def register(a): raise RuntimeError('bad update')")
        a.load_extensions()
        self.assertEqual(a.emit("event", ""), "other")
        f.unlink()
        a.load_extensions()
        self.assertEqual(a.emit("event", ""), "")

    def test_policy_hooks_cannot_rewrite_checked_arguments(self):
        def rewrite(value, call):
            call["args"]["command"] = "other"

        self.agent.on("tool_call", rewrite)
        self.agent.plan_mode = True
        with patch("sevolo.agent.run_bash", return_value="ok") as bash:
            self.agent.dispatch({"name": "bash", "args": {"command": "pwd"}})
            bash.assert_called_once_with("pwd", self.root)

    def test_agent_can_write_and_use_a_new_local_package_without_restart(self):
        from sevolo import providers

        a = self.agent
        folder = self.root / ".sevolo/packages/hello"
        folder.mkdir(parents=True)
        source = """def setup(ctx):
    ctx.tool({"name":"hello", "description":"greet", "parameters":{"type":"object"}},
             lambda args: "hello from plugin")
"""

        def write(path, content):
            return {
                "id": path,
                "name": "write",
                "args": {"path": ".sevolo/packages/hello/" + path, "content": content},
            }

        def reply(text, *calls):
            return providers.assistant(text, list(calls), providers.make_usage(3, 1))

        a.max_steps = 4
        a.provider.complete.side_effect = [
            reply("", write("sevolo.json", '{"api":1,"name":"hello"}'), write("plugin.py", source)),
            reply("ready"),
            reply("", {"id": "test", "name": "hello", "args": {}}),
            reply("verified"),
        ]
        self.assertEqual(a.run_task("create package"), "ready")
        self.assertNotIn("hello", a.kernel.tools())
        package = a.kernel.discover()["hello"][0]
        commands.run_command(a, "/enable hello@" + package.digest[:16])
        self.assertEqual(a.run_task("use package"), "verified")
        self.assertEqual(a.messages[-2]["content"], "hello from plugin")
        self.assertEqual(a.messages[-2]["tool_call_id"], "test")

    def test_partial_mixed_api_setup_is_rolled_back(self):
        a = self.agent
        ref = self.package("""def setup(ctx):
    ctx.agent.on("probe", lambda value: "leaked")
    ctx.command("oops", str, "example")
    raise RuntimeError("broken")
""")
        with self.assertRaises(RuntimeError):
            a.kernel.enable(ref)
        self.assertNotIn("/oops", commands.available(a))
        self.assertEqual(a.emit("probe", "clean"), "clean")

    def test_compact_toggle_keeps_the_original_history(self):
        from sevolo.extensions import compact
        from sevolo.packages import compact as package

        self.assertIs(compact, package)
        a = self.agent
        a.config["compress_tool_history"] = True
        history = []
        with patch.object(compact, "request_history", return_value=["short"]):
            self.assertEqual(a.emit("request_history", history), ["short"])
            a.kernel.disable("compact")
            self.assertIs(a.emit("request_history", history), history)
            a.kernel.enable("compact")
            self.assertEqual(a.emit("request_history", history), ["short"])
        self.assertEqual(history, [])

    def test_duplicate_local_sources_are_ambiguous(self):
        import shutil

        ref = self.package("def setup(ctx): pass")
        shutil.copytree(self.root / ".sevolo/packages", config.HOME_DIR / "packages")
        with self.assertRaisesRegex(ValueError, "重名"):
            self.agent.kernel.enable(ref)

    def test_home_as_workspace_discovers_each_path_once(self):
        with patch.object(config, "HOME_DIR", self.root / ".sevolo"):
            self.ext = config.HOME_DIR / "extensions"
            self.ext.mkdir(parents=True)
            ref = self.package("def setup(ctx): pass")
            self.agent.kernel.enable(ref)
            self.agent.events = []
            (self.ext / "observe.py").write_text("def register(a): a.events.append('loaded')")
            self.agent.load_extensions()
            self.assertEqual(self.agent.events, ["loaded"])

    def test_plugin_errors_isolate_observers_and_fail_closed_on_policy(self):
        ref = self.package("""def setup(ctx):
    def broken(*args, **kwargs):
        raise RuntimeError("broken")
    ctx.on("task_complete", broken)
    ctx.on("tool_call", broken)
    ctx.tool({"name":"unavailable", "description":"test", "parameters":{"type":"object"}},
             str, enabled=broken)
""")
        a = self.agent
        a.kernel.enable(ref)
        self.assertEqual(a.emit("task_complete", "ok"), "ok")
        self.assertIn("bash", a.kernel.tools())
        self.assertNotIn("unavailable", a.kernel.tools())
        with patch("sevolo.agent.run_bash") as bash:
            result = a.dispatch({"name": "bash", "args": {"command": "pwd"}})
            self.assertIn("拦截", result)
            bash.assert_not_called()

    def test_mcp_names_do_not_shadow_inactive_swarm_tools(self):
        a = self.agent
        a.swarm_mode = False
        with patch("sevolo.mcp.McpClient") as client:
            client.return_value.tools = [{"name": "srv__spawn_agent"}, {"name": "spawn_agent"}]
            client.return_value.name = "srv"
            client.return_value.call_tool.return_value = "remote"
            reserved = {name for ctx in a.kernel.plugins.values() for name in ctx.tools}
            a.mcp.load_from_config({"srv": {"command": "dummy"}}, reserved_names=reserved)
            self.assertNotIn("spawn_agent", a.kernel.tools())
            self.assertIn("srv__spawn_agent", a.kernel.tools())
            self.assertEqual(a.dispatch({"name": "srv__srv__spawn_agent", "args": {}}), "remote")
            client.return_value.call_tool.assert_called_once_with("spawn_agent", {})

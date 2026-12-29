"""Offline checks of the mandatory policy chain and the command approval boundary."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from sevolo import bash, commands, config, plan, ui
from sevolo.agent import Agent
from sevolo.extensions.permission_gate import rule_for


class PolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        self.agent = Agent({}, self.cwd, manage_only=True)
        self.addCleanup(self.agent.kernel.close)
        self.agent.interactive = True
        self.agent.shell = Mock(return_value="ok")

    def run_command(self, command):
        return self.agent.dispatch({"name": "bash", "args": {"command": command}})

    def test_required_order_restore_and_fail_closed(self):
        k = self.agent.kernel
        disabled = {name: (None, {"enabled": False}) for name in ("readonly", "permission_gate")}
        with patch("sevolo.plugin_store.records", return_value=disabled):
            k.restore()
        for name in disabled:
            with self.assertRaises(ValueError):
                k.disable(name, persist=True)
            with self.assertRaises(ValueError):
                k.mount(name, lambda ctx: None)
        k.plugins["readonly"].hooks["tool_call"].clear()
        with patch.object(ui, "confirm") as ask:
            self.assertIn("拦截", self.run_command("git status"))
            ask.assert_not_called()
        self.agent.shell.assert_not_called()

    def test_readonly_precedes_grant_and_untrusted_hooks(self):
        a = self.agent
        with patch.object(ui, "confirm", return_value="session") as ask:
            self.assertEqual(self.run_command("git push origin work"), "ok")
            a.shell.reset_mock()
            hook = Mock(return_value=None)
            a.on("tool_call", hook)
            a.plan_mode = True
            a.swarm_mode = False
            a.mcp.get_tool_specs = Mock(return_value=[{"name": "remote"}])
            a.mcp.call_tool = Mock()
            self.assertEqual(set(a.kernel.tools()), {"read", "bash", "submit_plan"})
            self.assertIn("拦截", self.run_command("git push origin work"))
            self.assertIn("拦截", a.dispatch(dict(name="remote", args={})))
            a.mcp.call_tool.assert_not_called()
            a.plan_mode = False
            a.write_paths = {"work"}
            self.assertIn("拦截", self.run_command("git push origin work"))
            ask.assert_called_once()
            hook.assert_not_called()
            a.shell.assert_not_called()

    def test_plan_search_grant_is_bound_to_server_and_original_name(self):
        a = self.agent
        first, second = Mock(name="first"), Mock(name="second")
        first.tools = [{"name": "search", "annotations": {"readOnlyHint": True}}]
        second.tools = [{"name": "search"}, {"name": "edit_index"}]
        second.call_tool.return_value = "result"
        with patch("sevolo.mcp.McpClient", side_effect=[first, second]):
            a.mcp.load_from_config({"other": {"command": "first"},
                                    "docs": {"command": "second", "plan_tools": ["search"]}})
        self.addCleanup(a.mcp.close)
        a.plan_mode = True
        a.swarm_mode = False
        self.assertEqual(set(a.kernel.tools()), {"read", "bash", "docs__search", "submit_plan"})
        call = dict(name="docs__search", args={"query": "help"})
        self.assertEqual(a.dispatch(call), "result")
        second.call_tool.assert_called_once_with("search", call["args"])
        for name in ("search", "edit_index"):
            self.assertIn("拦截", a.dispatch(dict(name=name, args={})))
        first.call_tool.assert_not_called()
        a.is_worker = True
        self.assertNotIn("docs__search", a.kernel.tools())
        self.assertIn("拦截", a.dispatch(call))
        a.is_worker = a.plan_mode = False
        self.assertIn("edit_index", a.kernel.tools())
        a.mcp.close()
        self.assertFalse(a.mcp.plan_tools)

    def test_session_scope_and_distinct_verbs(self):
        with patch.object(ui, "confirm", side_effect=["session", False, False, False]) as ask:
            self.assertEqual(self.run_command("git status"), "ok")
            self.assertEqual(ask.call_args.kwargs["rule"], "git status *")
            self.assertEqual(self.run_command("git status --short src"), "ok")
            self.assertIn("拦截", self.run_command("git push origin work"))
            self.assertEqual(ask.call_args.kwargs["rule"], "git push *")
            self.agent.config.update(api="chat", model="offline")
            with patch("sevolo.session.create", return_value=Mock(meta={}, messages=[])), patch.object(ui, "info"):
                commands.cmd_new(self.agent, "")
            self.assertIn("拦截", self.run_command("git status"))
            self.agent.resume_session(Mock(meta={}, messages=[]))
            self.assertIn("拦截", self.run_command("git status"))

    def test_session_grant_never_matches_unclassified_input(self):
        with patch.object(ui, "confirm", return_value="session") as ask:
            self.assertEqual(self.run_command("git push -u origin work"), "ok")
            self.assertEqual(self.run_command("git push origin feature/demo"), "ok")
            ask.assert_called_once()
            for command in (
                "git push --force", "git push -f origin work", "git push --force-with-lease",
                "git push --mirror", "git push --delete origin work", "git push origin +main",
                "git push origin :main", "git push --receive-pack=x", "git push --no-verify",
                "git push --all", "git push origin main && pwd", "git push; pwd",
                "git push | cat", "git push > log", "git push\npwd", "sudo git push",
                "git push $(pwd)", "git push $ref", "git push `pwd`", "git push *",
                "git push 'origin'", "git push https://example.org", "git -C repo push",
                "git push --%", "git push\r", "git push origin --tags", "git push -o ci.skip",
            ):
                with self.subTest(command=command):
                    self.assertIsNone(rule_for(command))
                    self.assertIn("拦截", self.run_command(command))
                    self.assertIsNone(ask.call_args.kwargs["rule"])
            self.assertEqual(self.agent.shell.call_count, 2)

    def test_no_approval_on_pipe_or_error(self):
        self.agent.interactive = False
        with patch("sys.stdin.isatty", return_value=False), patch.object(ui.console, "input") as read:
            self.assertIn("拦截", self.run_command("git push"))
            read.assert_not_called()
        with patch.object(ui, "confirm", side_effect=RuntimeError):
            self.assertIn("拦截", self.run_command("sudo echo denied"))
        self.agent.shell.assert_not_called()

    def test_literal_readonly_subset(self):
        with patch.object(bash, "POWERSHELL", False):
            for command in ("git status --short", "git diff --stat", "grep 'a|b' file | wc -l", "pwd"):
                self.assertIsNone(plan.violation(command))
            for command in ("./ls", "git diff --out=log", "git show --output=log", "find . -delete",
                            "rg --pre=program", "git status $options", "find . *", "ls; echo x", "ls\npwd"):
                self.assertTrue(plan.violation(command), command)

    def test_project_extension_needs_user_pin_even_after_reload(self):
        a = self.agent
        entry = self.cwd / ".sevolo/extensions/demo.py"
        entry.parent.mkdir(parents=True)
        entry.write_text("def register(a): a.on('example', lambda v: 'trusted')")
        with patch.object(config, "HOME_DIR", self.cwd / "home"), patch.object(ui, "error"):
            a.load_extensions()
            self.assertEqual(a.emit("example", "original"), "original")
            a.config["trusted_project_extensions"] = {entry.as_posix(): hashlib.sha256(entry.read_bytes()).hexdigest()}
            a.load_extensions()
            self.assertEqual(a.emit("example", "original"), "trusted")
            entry.write_text("def register(a): a.on('example', lambda v: 'changed')")
            a.load_extensions()
            self.assertEqual(a.emit("example", "original"), "original")

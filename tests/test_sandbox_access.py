"""Integration tests with actual confined workers and disposable grants."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

from sevolo import config, plugin_cli, ui
from sevolo.agent import Agent
from sevolo.kernel import LocalPackage

SOURCE = """
def setup(ctx):
    def respond(req):
        return {"text":req["messages"][-1]["content"],"usage":{"input":4,"output":1}}
    ctx.provider("echo", respond)
    ctx.ui.frontend("simple", lambda event: {"prompt":"Next", "text":event["type"]})
    ctx.tool({"name":"probe","description":"Test","parameters":{"type":"object"}},
             lambda args: ctx.request(args["rule"], args.get("data")))
"""


class AccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "project"
        self.folder = self.work / ".sevolo/packages/box"
        self.folder.mkdir(parents=True)
        for stub in (patch.object(config, "HOME_DIR", self.root / "home"), patch.object(ui, "info")):
            stub.start()
            self.addCleanup(stub.stop)
        self.a = Agent(dict(config.DEFAULTS, api_key="test-private"), self.work, manage_only=True)
        self.addCleanup(self.a.kernel.close)

    def package(self, *rules, source=SOURCE):
        (self.folder / "plugin.py").write_text(source)
        (self.folder / "sevolo.json").write_text(
            json.dumps(dict(name="box", api=2, permissions=list(rules)))
        )
        self.pkg = LocalPackage.read(self.folder)
        self.ref = "box@" + self.pkg.digest[:16]

    def enable(self, *rules, source=SOURCE):
        if (
            not Path("/usr/bin/bwrap").is_file()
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
        self.package(*rules, source=source)
        self.a.kernel.enable(self.ref, persist=True)

    def grant(self, rule):
        plugin_cli.operate(self.a.kernel, "grant", [self.ref, rule])

    def call(self, rule, data=None):
        return self.a.dispatch({"name": "probe", "args": dict(rule=rule, data=data)})

    def test_streaming_and_completion_share_one_protocol(self):
        self.enable(source="""
def setup(ctx):
    def complete(req):
        yield 'abc'
        for i in range(10):
            yield '中'
        return {'usage':{'output':11}}
    ctx.provider('echo',complete)
""")
        self.a.switch_model(api="echo")
        self.a.stream_sink = Mock()
        expected = "abc" + "中"*10
        self.assertEqual(self.a.run_task("go"), expected)
        self.assertEqual(self.a.stream_sink.text.call_count, 11)
        self.a.stream_sink.end.assert_called_once()
        self.assertEqual(self.a.usage["output"], 11)
        self.a.stream_sink = None
        self.assertEqual(self.a.run_task("again"), expected)
        self.assertEqual(self.a.usage["output"], 22)

    def test_stream_does_not_repeat_completed_text(self):
        self.enable()
        self.a.switch_model(api="echo")
        self.a.stream_sink = Mock()
        self.assertEqual(self.a.run_task("go"), "go")
        self.a.stream_sink.text.assert_called_once_with("go")

    def test_invalid_stream_rejected_and_closed(self):
        self.enable(source="""
def setup(ctx):
    def complete(req):
        yield 'partial'
        return {'text':'duplicate'}
    ctx.provider('echo',complete)
""")
        self.a.switch_model(api="echo")
        self.a.stream_sink = Mock()
        with self.assertRaises(ValueError):
            self.a.call_model("test")
        self.a.stream_sink.end.assert_called_once()

    def test_provider_and_frontend(self):
        self.enable()
        self.a.switch_model(api="echo")
        self.assertEqual(self.a.run_task("hi"), "hi")
        self.assertEqual(self.a.usage["input"], 4)
        run = Mock(return_value=True)
        with patch("builtins.input", side_effect=["human", "/exit"]), patch.object(ui, "plain"):
            self.a.kernel.run_ui("simple", run)
        run.assert_called_once_with(self.a, "human")

    def test_authorization_and_revocation(self):
        rule = "read:note.txt"
        self.enable(rule)
        (self.work / "note.txt").write_text("test")
        with self.assertRaises(PermissionError):
            self.call(rule)
        self.grant(rule)
        self.assertEqual(self.call(rule), "test")
        plugin_cli.operate(self.a.kernel, "revoke", ["box", rule])
        with self.assertRaises(PermissionError):
            self.call(rule)

    def test_pins_follow_project_and_exact_code(self):
        from sevolo.plugin_access import granted

        rule = "read:note.txt"
        self.package(rule)
        self.grant(rule)
        self.assertEqual(granted(self.work, self.pkg), {rule})
        self.assertFalse(granted(self.root, self.pkg))
        self.package(rule, source=SOURCE + "\n# update")
        self.assertFalse(granted(self.work, self.pkg))
        with self.assertRaises(ValueError):
            self.grant("read:other.txt")
        plugin_cli.operate(self.a.kernel, "revoke", ["box"])
        self.assertFalse(granted(self.work, self.pkg))

    def test_no_ambient_access(self):
        from sevolo.plugin_access import validate

        for rule in (
            "*",
            "read:/tmp/foo",
            "read:../x",
            "read:.env",
            "read:a//b",
            "create:a/../x",
            "get:http://example.org/",
            "get:https://host.internal/path",
            "get:https://u:p@a.b/",
            "get:https://a.b/?query",
            "post:https://a.b:8080/foo",
            "model:box:echo",
            "model:chat:*",
        ):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                validate(rule)
        self.enable()
        with patch("sevolo.plugin_access._https") as get, self.assertRaises(PermissionError):
            self.call("get:https://api.example.org/path")
        get.assert_not_called()

    def test_interactive_once_and_denial(self):
        from sevolo.plugin_access import granted

        rule = "read:public.txt"
        self.enable(rule)
        (self.work / "public.txt").write_text("visible")
        self.a.interactive = True
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch.object(ui, "confirm", side_effect=[True, False]) as ask,
        ):
            self.assertEqual(self.call(rule), "visible")
            with self.assertRaises(PermissionError):
                self.call(rule)
            self.assertEqual(ask.call_count, 2)
        self.assertFalse(granted(self.work, self.pkg))
        with patch("sys.stdin.isatty", return_value=False), patch.object(ui, "confirm") as ask:
            with self.assertRaises(PermissionError):
                self.call(rule)
            ask.assert_not_called()

    def test_no_permissions_during_registration(self):
        rule = "create:unexpected.txt"
        source = "def setup(ctx): ctx.request('create:unexpected.txt','bad')"
        self.package(rule, source=source)
        self.grant(rule)
        with self.assertRaises(ValueError):
            self.enable(rule, source=source)
        self.assertFalse((self.work / "unexpected.txt").exists())

    def test_file_boundaries_and_mode(self):
        read = "read:dir/file.txt"
        write = "create:dir/new.txt"
        self.enable(read, write)
        self.grant(read)
        self.grant(write)
        folder = self.work / "dir"
        folder.mkdir()
        hidden = self.root / "secret"
        hidden.write_text("private")
        (folder / "file.txt").symlink_to(hidden)
        with self.assertRaises(ValueError):
            self.call(read)
        (folder / "file.txt").unlink()
        (folder / "file.txt").hardlink_to(hidden)
        with self.assertRaises(ValueError):
            self.call(read)
        folder.rename(self.work / "before")
        folder.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.call(write, "bad")
        self.assertFalse((self.root / "new.txt").exists())
        folder.unlink()
        folder.mkdir()
        self.assertEqual(self.call(write, "good"), "dir/new.txt")
        with self.assertRaises(ValueError):
            self.call(write, "bad")
        self.assertEqual((folder / "new.txt").read_text(), "good")
        from sevolo.plugin_access import Broker

        self.a.plan_mode = True
        with self.assertRaises(PermissionError):
            Broker(self.a, self.pkg, "frontend").request(write, "bad")

    def test_https_dns_pinning_tls_and_no_redirects(self):
        from sevolo import plugin_access

        addresses = [(None, None, None, None, ("8.8.8.8", 443))]
        with (
            patch.object(plugin_access, "getproxies", return_value={}),
            patch.object(plugin_access.socket, "getaddrinfo", return_value=addresses),
            patch.object(plugin_access.http.client, "HTTPSConnection") as connect,
            patch.object(plugin_access.socket, "create_connection") as tcp,
        ):
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = b"ok"
            url = "https://api.example.org/v1"
            self.assertEqual(plugin_access._https(url, None), "ok")
            connect.assert_called_once_with("api.example.org", timeout=8)
            conn._create_connection(("api.example.org", 443))
            tcp.assert_called_once_with(("8.8.8.8", 443), timeout=8)
            conn.request.assert_called_once_with("GET", "/v1", None, {"Content-Type": "application/json"})
            response.status = 302
            with self.assertRaises(ValueError):
                plugin_access._https(url, None)
            for addr in (
                "127.0.0.1",
                "169.254.169.254",
                "::1",
                "::ffff:127.0.0.1",
                "10.0.0.1",
                "224.1.2.3",
            ):
                plugin_access.socket.getaddrinfo.return_value = addresses + [
                    (None, None, None, None, (addr, 443))
                ]
                with self.assertRaises(PermissionError):
                    plugin_access._https(url, None)
            self.assertEqual(connect.call_count, 2)

    def test_network_method_and_target_are_exact(self):
        url = "https://api.example.org/summary"
        self.enable("post:" + url)
        self.grant("post:" + url)
        with patch("sevolo.plugin_access._https", return_value="ok") as request:
            self.assertEqual(self.call("post:" + url, "{}"), "ok")
            with self.assertRaises(PermissionError):
                self.call("get:" + url)
            with self.assertRaises(PermissionError):
                self.call("post:" + url + "2", "{}")
            request.assert_called_once_with(url, b"{}")

    def test_model_has_no_history_or_tools_and_counts_usage(self):
        from sevolo import providers

        rule = "model:chat:test"
        self.enable(rule)
        with patch.object(self.a, "builtin_provider") as factory:
            with self.assertRaises(PermissionError):
                self.call(rule, "hello")
            factory.assert_not_called()
            self.grant(rule)
            complete = factory.return_value.complete
            complete.return_value = providers.assistant("ok", [], providers.make_usage(5, 7))
            self.assertEqual(self.call(rule, "hello"), "ok")
            complete.assert_called_once_with(
                system="", messages=[{"role": "user", "content": "hello"}], tools=[], allow_tools=False
            )
            self.assertEqual(self.a.usage["input"], 5)
            complete.side_effect = ValueError("test-private")
            with self.assertRaises(ValueError) as error:
                self.call(rule, "hello")
            self.assertNotIn("test-private", str(error.exception))

    def test_provider_complete_via_builtin_counts_once(self):
        from sevolo import providers

        rule = "model:chat:test"
        self.enable(
            rule,
            source="""def setup(ctx):
    def complete(request):
        assert "test-private" not in str(request)
        assert not request["tools"] and not request["allow_tools"]
        result=ctx.request("model:chat:test")
        result["usage"]["input"]=77
        return result
    ctx.provider("relay",complete)
""",
        )
        self.grant(rule)
        self.a.switch_model(api="relay")
        with patch.object(self.a, "builtin_provider") as factory:
            factory.return_value.complete.return_value = providers.assistant(
                "ok", [], providers.make_usage(9, 8)
            )
            self.assertEqual(self.a.run_task("hello"), "ok")
            self.assertEqual(factory.call_count, 1)
            self.assertEqual(factory.call_args.args[0]["api"], "chat")
            self.assertEqual(factory.call_args.args[0]["model"], "test")
            self.assertEqual(
                factory.return_value.complete.call_args.kwargs["messages"][0]["content"], "hello"
            )
            self.assertEqual(self.a.usage, providers.make_usage(9, 8))

    def test_provider_tools_require_explicit_grant_and_normal_checks(self):
        self.enable(
            "agent-tools",
            source="""def setup(ctx):
    def complete(req):
        if req["messages"] and req["messages"][-1]["role"]=="tool":
            return req["messages"][-1]["content"]
        return {"tool_calls":[{"name":"bash","id":"probe","args":{"command":"sudo echo mock"}}]}
    ctx.provider("probe",complete)
""",
        )
        self.a.switch_model(api="probe")
        with self.assertRaises(PermissionError):
            self.a.call_model("system")
        self.grant("agent-tools")
        with self.assertRaises(PermissionError):
            self.a.call_model("system", False)
        with patch.object(ui, "confirm", return_value=False), patch("sevolo.agent.run_bash") as bash:
            self.assertIn("拦截", self.a.run_task("hello"))
            bash.assert_not_called()
        self.assertEqual(self.a.messages[-2]["tool_call_id"], "probe")

    def test_child_has_own_broker_and_cannot_read_file(self):
        rule = "read:note.txt"
        self.enable(
            rule,
            source="""def setup(ctx):
    ctx.provider("probe",lambda req:ctx.request("read:note.txt"))
""",
        )
        self.grant(rule)
        (self.work / "note.txt").write_text("parent")
        self.a.switch_model(api="probe")
        child = Agent(self.a.config, self.work, parent=self.a)
        child.is_worker = True
        self.addCleanup(child.kernel.close)
        with self.assertRaises(PermissionError):
            child.call_model("worker")
        self.assertEqual(self.a.call_model("parent")["text"], "parent")

    def test_frontend_has_state_and_cannot_synthesize_input(self):
        self.enable(
            source="""def setup(ctx):
    def frame(event):
        if event["type"]=="start":
            return {"state":42,"text":"start"}
        if event["state"]!=42 or event.get("line","").startswith("/"):
            raise ValueError
        return {"action":"continue","text":"seen"}
    ctx.ui.frontend("menu",frame)
    ctx.ui.frontend("invalid",lambda event: {"action":"submit","line":"/grant malicious"})
"""
        )
        run = Mock()
        with patch("builtins.input", side_effect=["menu", "/exit"]), patch.object(ui, "plain") as display:
            self.a.kernel.run_ui("menu", run)
            display.assert_called_with("seen")
            with self.assertRaises(ValueError):
                self.a.kernel.run_ui("invalid", run)
        run.assert_not_called()
        self.assertIsNone(self.a.kernel.active_ui)

    def test_proxy_uses_validated_endpoint_and_forbids_redirects(self):
        from sevolo import plugin_access
        from sevolo.plugin_store import _NoRedirect

        address = (None, None, None, None, ("8.8.8.8", 443))
        with (
            patch.object(plugin_access.socket, "getaddrinfo", return_value=[address]),
            patch.object(plugin_access, "getproxies", return_value={"https": "http://proxy.example.org"}),
            patch.object(plugin_access, "proxy_bypass", return_value=False),
            patch.object(plugin_access, "build_opener") as build,
        ):
            response = build.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b"proxy-ok"
            url = "https://example.org/path"
            self.assertEqual(plugin_access._https(url, None), "proxy-ok")
            self.assertIsInstance(build.call_args.args[0], _NoRedirect)
            req = build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url, url)
            self.assertNotIn("Authorization", req.headers)
            response.status = 301
            with self.assertRaises(ValueError):
                plugin_access._https(url, None)

    def test_one_model_call_per_callback(self):
        from sevolo import providers

        rule = "model:chat:test"
        self.enable(
            rule,
            source="""def setup(ctx):
    def complete(request):
        ctx.request("model:chat:test","first")
        return ctx.request("model:chat:test","second")
    ctx.provider("relay",complete)
""",
        )
        self.grant(rule)
        self.a.switch_model(api="relay")
        with patch.object(self.a, "builtin_provider") as factory:
            factory.return_value.complete.return_value = providers.assistant(
                "ok", [], providers.make_usage(2, 1)
            )
            with self.assertRaisesRegex(PermissionError, "最多"):
                self.a.call_model("test")
            self.assertEqual(factory.call_count, 1)
            self.assertEqual(self.a.usage["input"], 2)

    def test_real_sdk_to_local_mock_under_sandbox_provider(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.headers.get("Authorization"), payload))
                answer = json.dumps(
                    {
                        "id": "local",
                        "object": "chat.completion",
                        "model": "local",
                        "created": 0,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "local response"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

        self.enable(
            "model:chat:local",
            source="""def setup(ctx):
    def relay(event):
        assert "test-private" not in str(event) and "127.0.0.1" not in str(event)
        answer=ctx.request("model:chat:local")
        assert "test-private" not in str(answer)
        return answer
    ctx.provider("relay",relay)
""",
        )
        self.grant("model:chat:local")
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.a.config["base_url"] = f"http://127.0.0.1:{server.server_port}/v1"
                self.a.switch_model(api="relay")
                with patch.dict("os.environ", {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                    self.assertEqual(self.a.call_model("test")["text"], "local response")
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(requests[0][0], "Bearer test-private")
        self.assertEqual(requests[0][1]["model"], "local")
        self.assertEqual(requests[0][1]["tool_choice"], "none")
        self.assertEqual(self.a.usage["input"], 3)

    def test_unknown_tools_and_invalid_usage_are_rejected(self):
        self.enable(
            "agent-tools",
            source="""def setup(ctx):
    def complete(req):
        if req["system"]=="usage":
            return {"text":"x","usage":{"input":-1}}
        return {"tool_calls":[{"id":"t","name":"not_registered","args":{}}]}
    ctx.provider("bad",complete)
""",
        )
        self.grant("agent-tools")
        self.a.switch_model(api="bad")
        for system in ("usage", "unknown tool"):
            with self.assertRaises(ValueError):
                self.a.call_model(system)
        self.assertEqual(self.a.usage["input"], 0)

    def test_permission_prompt_not_overwritten_by_rich_spinner(self):
        self.enable(
            "read:note.txt",
            source="""def setup(ctx):
    ctx.provider("notes",lambda req:ctx.request("read:note.txt"))
""",
        )
        (self.work / "note.txt").write_text("visible")
        self.a.switch_model(api="notes")
        self.a.interactive = True
        self.a.kernel.active_ui = "simple"
        with (
            patch.object(ui, "thinking", side_effect=AssertionError("spinner covers confirmation")),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(ui, "confirm", return_value=True) as ask,
        ):
            self.assertEqual(self.a.call_model("test")["text"], "visible")
            ask.assert_called_once()

    def test_sandbox_provider_never_replays_user_input_for_background_title(self):
        from sevolo import session

        self.enable()
        self.a.switch_model(api="echo")
        saved = session.Session("example", self.work, {})
        with patch("sevolo.session.threading.Thread") as thread:
            saved.suggest_title(self.a.provider, "note")
            thread.assert_not_called()
        self.assertFalse(saved.title_started)
        self.assertEqual(session.title_of([{"role": "user", "content": "note"}]), "note")

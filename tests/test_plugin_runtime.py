import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sevolo import commands, config, providers
from sevolo.agent import Agent


def offline(settings):
    provider = Mock(spec=["complete"])
    provider.complete.return_value = providers.assistant(settings["model"], [], providers.make_usage(3, 1))
    return provider


class PluginRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for stub in (
            patch.object(config, "HOME_DIR", self.root / "home"),
            patch("sevolo.agent.make_provider", side_effect=offline),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.a = Agent(dict(config.DEFAULTS, model="offline"), self.root)
        self.addCleanup(self.a.kernel.close)

    def test_provider_switch_and_unload(self):
        a = self.a
        a.kernel.mount("demo", lambda ctx: ctx.provider("echo", offline))
        commands.run_command(a, "/api echo")
        self.assertEqual(a.config["api"], "echo")
        a.stream_sink = Mock()
        self.assertEqual(a.run_task("question"), "offline")
        self.assertFalse(a.last_answer_streamed)
        self.assertEqual(a.usage["input"], 3)
        with self.assertRaises(ValueError):
            a.kernel.disable("demo")
        a.switch_model(api="chat")
        a.kernel.disable("demo")
        self.assertNotIn("echo", a.kernel.providers())

    def test_ui_registration(self):
        def setup(ctx):
            ctx.ui.status(lambda: "ready")
            ctx.ui.panel(lambda: "example")

        self.a.kernel.mount("display", setup)
        self.assertIn("ready", self.a.kernel.render("status"))
        self.assertIn("example", self.a.kernel.render("panel"))
        self.a.kernel.disable("display")
        self.assertNotIn("example", self.a.kernel.render("panel"))

    def test_streaming_adapter_and_child_factory_are_scoped(self):
        from sevolo import swarm

        def factory(cfg):
            instance = offline(cfg)
            instance.stream = Mock(
                return_value=providers.assistant("stream", [], providers.make_usage(2, 2))
            )
            return instance

        a = self.a

        def setup(ctx):
            ctx.provider("custom", factory)
            ctx.command("only_parent", lambda agent, arg: None, "test")

        a.kernel.mount("bundle", setup)
        a.switch_model(api="custom")
        a.stream_sink = Mock()
        self.assertEqual(a.run_task("question"), "stream")
        self.assertTrue(a.last_answer_streamed)
        a.stream_sink.end.assert_called_once()
        sub = a.subagents.spawn("read", "probe", 2, role="explorer")
        sub.model = "other"
        child = swarm.make_child(a, "read", swarm.EXPLORER_SECTION, 2, sub)
        self.assertEqual(child.run_task("probe"), "other")
        self.assertNotIn("/only_parent", commands.available(child))
        self.assertIsNot(a.provider, child.provider)

    def test_conflicts_and_invalid_provider_leave_existing_agent_intact(self):
        a = self.a
        before = a.provider
        with self.assertRaises(ValueError):
            a.kernel.mount("conflict", lambda ctx: ctx.provider("chat", offline))
        with self.assertRaises(ValueError):
            a.kernel.mount("conflict", lambda ctx: ctx.ui.frontend("terminal", print))
        a.kernel.mount("bad", lambda ctx: ctx.provider("invalid", lambda _: object()))
        with self.assertRaises(ValueError):
            a.switch_model(api="invalid")
        self.assertIs(a.provider, before)
        self.assertEqual(a.config["api"], "chat")

    def test_activated_frontend_and_isolated_widgets(self):
        a = self.a
        run_one = Mock()

        def frontend(agent, run):
            with self.assertRaises(ValueError):
                agent.kernel.disable("screen")
            run(agent, "question")

        def setup(ctx):
            ctx.ui.frontend("demo", frontend)
            ctx.ui.panel(lambda: 1 / 0)
            ctx.ui.panel(lambda: "line 1\nline 2")
            ctx.ui.badge(lambda: "\033[31mhello")

        a.kernel.mount("screen", setup)
        a.kernel.run_ui("demo", run_one)
        run_one.assert_called_once_with(a, "question")
        self.assertEqual(a.kernel.render("panel"), ["line 1", "line 2"])
        self.assertNotIn("\033", a.kernel.render("badge")[0])
        a.kernel.disable("screen")
        with self.assertRaises(ValueError):
            a.kernel.run_ui("demo", run_one)

    def test_bundled_protocol_factories_preserve_sdk_options(self):
        from sevolo.packages import providers as adapters

        self.assertIs(adapters, providers)
        self.assertEqual(set(self.a.kernel.providers()), {"chat", "responses", "anthropic"})
        for api in ("chat", "responses", "anthropic"):
            factory = Mock()
            with patch.dict(providers.PROVIDERS, {api: factory}):
                providers.make_provider(
                    dict(
                        api=api,
                        model="local",
                        base_url=None,
                        api_key="offline",
                        anthropic_input_includes_cache=True,
                        effort="low",
                    )
                )
            extra = [True] if api == "anthropic" else []
            factory.assert_called_once_with("local", None, "offline", *extra, effort="low")

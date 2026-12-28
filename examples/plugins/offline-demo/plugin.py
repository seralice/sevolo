"""Offline smoke test. No network, model calls, or tool calls."""

from sevolo import providers


class OfflineProvider:
    def __init__(self, settings):
        self.model = settings["model"]

    def complete(self, system, messages, tools, allow_tools=True):
        return providers.assistant("离线插件已就绪", [], providers.make_usage())


def preview(agent, run_one):
    print("Sevolo · 离线插件演示")
    print("当前协议", agent.config["api"])
    print("工具", ", ".join(tool["name"] for tool in agent.tool_specs()))


def setup(ctx):
    ctx.provider("offline", OfflineProvider)
    ctx.ui.frontend("preview", preview)
    ctx.ui.badge(lambda: "离线演示" if ctx.agent.config["api"] == "offline" else "")
    ctx.ui.status(lambda: "offline-demo")

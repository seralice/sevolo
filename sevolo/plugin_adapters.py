"""Trusted adapters. Only JSON crosses the process boundary, never an Agent or SDK client."""

from dataclasses import dataclass, replace
import re

from sevolo import providers, ui
from sevolo.plugin_access import Broker, granted
from sevolo.plugin_sandbox import invoke, text


@dataclass(frozen=True)
class ProviderFactory:
    agent: object
    package: object
    wheels: tuple
    name: str

    def bind(self, agent):
        return replace(self, agent=agent)

    def __call__(self, settings):
        return Provider(self, settings["model"])


class Provider:
    # Replaying the first user message can repeat a permission request or a paid operation.
    allow_background_title = False

    def __init__(self, factory, model):
        self.factory = factory
        self.model = model

    def complete(self, system, messages, tools, allow_tools=True):
        return self._turn(system, messages, tools, allow_tools, None)

    def stream(self, system, messages, tools, allow_tools, sink):
        return self._turn(system, messages, tools, allow_tools, sink)

    def _turn(self, system, messages, tools, allow_tools, sink):
        f = self.factory
        broker = Broker(f.agent, f.package, "provider")
        broker.sink = sink
        broker.parts = []
        enabled = allow_tools and "agent-tools" in granted(f.agent.cwd, f.package)
        request = dict(
            model=self.model,
            system=system,
            messages=messages,
            tools=tools if enabled else [],
            allow_tools=enabled,
        )
        broker.turn = {k: v for k, v in request.items() if k != "model"}
        try:
            reply = invoke(f.package, f.wheels, "provider", f.name, request, broker=broker)
            message = self._parse(reply, broker, enabled, tools)
            if broker.parts:
                if message["text"]:
                    raise ValueError("流式协议不可重复返回正文")
                message["text"] = "".join(broker.parts)
            elif sink is not None and message["text"]:
                sink.text(message["text"])
            return message
        except BaseException:
            # A paid response can precede a malformed plugin response. Successful turns
            # are accounted by Agent.call_model, which will not run on this path.
            if broker.model_usage is not None:
                f.agent.add_usage(broker.model_usage)
            raise

    @staticmethod
    def _parse(reply, broker, enabled, tools):
        if isinstance(reply, str):
            reply = {"text": reply}
        if not isinstance(reply, dict):
            raise ValueError("沙箱协议返回值无效")
        usage = providers.make_usage()
        reported = reply.get("usage", {})
        if not isinstance(reported, dict):
            raise ValueError("沙箱协议用量无效")
        for key, count in reported.items():
            if key not in usage or type(count) is not int or not 0 <= count <= 10**9:
                raise ValueError("沙箱协议用量无效")
            usage[key] = count
        calls = reply.get("tool_calls", [])
        if not isinstance(calls, list) or len(calls) > 32:
            raise ValueError("沙箱工具调用无效")
        if calls:
            if not enabled:
                raise PermissionError("该协议本轮无权调用 Agent 工具")
            broker.authorize("agent-tools")
            names = {spec["name"] for spec in tools}
            ids = set()
            for call in calls:
                if (
                    not isinstance(call, dict)
                    or call.keys() != {"id", "name", "args"}
                    or not isinstance(call["id"], str)
                    or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", call["id"])
                    or call["id"] in ids
                    or not isinstance(call["name"], str)
                    or call["name"] not in names
                    or not isinstance(call["args"], dict)
                ):
                    raise ValueError("沙箱工具名称、参数或 ID 无效")
                ids.add(call["id"])
        return providers.assistant(text(reply.get("text", "")), calls, broker.model_usage or usage)


def frontend(call, name):
    """The guest renders and handles events. Only literal human input may start a task."""
    from sevolo.commands import run_command

    def run(agent, run_one):
        state = None

        def render(kind, **fields):
            nonlocal state
            frame = call("frontend", name, dict(type=kind, state=state, **fields))
            if not isinstance(frame, dict) or frame.keys() - {"text", "prompt", "state", "action"}:
                raise ValueError("沙箱界面返回格式无效")
            action = frame.get("action", "submit" if kind == "input" else "continue")
            if action not in ("continue", "exit", "submit") or action == "submit" and kind != "input":
                raise ValueError("沙箱界面动作无效")
            state = frame.get("state", state)
            if frame.get("text"):
                ui.plain(text(frame["text"]))
            prompt = text(frame.get("prompt", name)).splitlines()
            return action, (prompt[0][:100] if prompt else name)

        action, prompt = render("start")
        while action != "exit":
            try:
                line = input(f"[{name}] {prompt} > ").strip()
                if not line:
                    continue
                if line.startswith("/"):
                    run_command(agent, line)
                    continue
                action, prompt = render("input", line=line)
                if action == "submit":
                    ok = run_one(agent, line)
                    action, prompt = render("result", ok=bool(ok))
            except (EOFError, SystemExit):
                return
            except KeyboardInterrupt:
                ui.info("已中断")
            except (ValueError, PermissionError) as exc:
                ui.error(str(exc))

    return run

"""Built-in file and shell tools. The host enforces policy before dispatch."""

from sevolo import file_tools, scopes
from sevolo.bash import BASH_TOOL


def setup(ctx):
    agent = ctx.agent

    def shell(args):
        command = args.get("command")
        if not command:
            return "缺少command参数"
        return agent.shell(command)

    def file(name, args):
        if name == "read" and agent.is_worker:
            return scopes.capture(agent, args)
        return agent.files.run(name, args)

    ctx.tool(BASH_TOOL, shell)
    for spec in file_tools.TOOLS:
        ctx.tool(spec, lambda args, name=spec["name"]: file(name, args))

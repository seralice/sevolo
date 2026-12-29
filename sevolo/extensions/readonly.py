"""Mandatory workspace and read-only policy. Runs before any interactive approval."""

from sevolo import plan, scopes

READ = {"read", "bash"}


def setup(ctx):
    agent = ctx.agent

    def visible(owner, name):
        if owner is None:  # MCP
            if agent.write_paths:
                return False
            return not agent.plan_mode or (not agent.is_worker and name in agent.mcp.plan_tools)
        if agent.is_worker and owner != "workspace":
            return False
        if agent.plan_mode:
            return ((owner == "workspace" and name in READ) or owner == "swarm"
                    or (owner == "planning" and name == "submit_plan"))
        return True

    def check(_, call):
        name, args = call["name"], call["args"]
        if name == "bash" and (not isinstance(args.get("command"), str) or not args["command"].strip()):
            return "缺少有效命令"
        if agent.plan_mode:
            if name == "bash":
                return plan.violation(args["command"])
            if agent.mcp.has_tool(name) and visible(None, name):
                return None
            if not any(name in ctx.tools and visible(owner, name)
                       for owner, ctx in agent.kernel.plugins.items()):
                return "计划模式禁止修改文件或调用未知工具"
        return scopes.guard(agent, name, args)

    ctx.on("tool_visible", visible)
    ctx.on("tool_call", check)

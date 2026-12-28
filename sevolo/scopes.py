"""Core write leases and versioned reads shared by background tasks."""
from pathlib import Path

from sevolo import plan


def canonical(agent, path):
    root = Path(agent.cwd).resolve()
    return (root / path).resolve().relative_to(root).as_posix()


def conflict(agent, path):
    return any(path in s.paths for s in agent.subagents.active())


def guard(agent, name, args):
    if agent.write_paths:
        if name not in ("read", "edit", "write", "bash"):
            return "限定路径的 worker 不允许调用其他工具"
        if name == "bash":
            return plan.violation(args.get("command", ""))
        if (
            name in ("edit", "write")
            and canonical(agent, args["path"]) not in agent.write_paths
        ):
            return "文件超出分配的 paths"
    elif (
        agent.subagents
        and name in ("edit", "write")
        and agent.subagents.active()
        and conflict(agent, canonical(agent, args["path"]))
    ):
        return "文件正由 worker 占用，请先等它结束"
    return None


def capture(agent, args):
    """Keep only version and actual returned ranges. Never trust locations in prose."""
    result = agent.files.run("_capture", args)
    if isinstance(result, str):
        return result
    page, digest, first, count = result
    if count:
        with agent.evidence_lock:
            agent.evidence.append((args["path"], digest, first, first + count))
    return page

"""Single-task scheduling, scoped writes and per-task usage for Swarm."""

import re
import threading
from pathlib import Path

from sevolo import plan
from sevolo.extensions.output_limit import MAX_OUTPUT
from sevolo.file_tools import LINE, TEXT

DEFAULT_TURNS = {"explorer": 10, "worker": 30, "reviewer": 12, "verifier": 15}
DEFAULT_TOKENS = 5_000_000


def spec(tool, description, required=(), **properties):
    return {
        "name": tool,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


TOOLS = [
    spec(
        "spawn_agent",
        "Start one independent task immediately in the background. Default: read-only explorer. "
        "Call once per task; keep working while it runs. Give a self-contained goal, constraints and expected evidence.",
        ("task",),
        task=TEXT,
        name=TEXT,
        role={"type": "string", "enum": list(DEFAULT_TURNS)},
        paths={
            "type": "array",
            "items": TEXT,
            "minItems": 1,
            "description": "Required for worker. Exact workspace-relative files it may edit.",
        },
    ),
    spec(
        "wait_agent",
        "Wait for the named task, or all outstanding tasks if omitted. Reports arrive once. "
        "Use only when blocked on their findings.",
        name=TEXT,
    ),
    spec(
        "send_message",
        "Steer an active task at its next step.",
        ("name", "message"),
        name=TEXT,
        message=TEXT,
    ),
    spec(
        "close_agent",
        "Stop one unneeded task. Already finished reports remain available.",
        ("name",),
        name=TEXT,
    ),
    spec(
        "read_evidence",
        "Import exact numbered lines previously read by a named agent, checking the file version. "
        "Registers just those lines for edit. Use ordinary read for changed files or missing ranges.",
        ("name", "path", "offset", "limit"),
        name=TEXT,
        path=TEXT,
        offset=LINE,
        limit=LINE,
    ),
]


class Budget:
    """Admission threshold. Already issued requests still report their full usage."""

    def __init__(self, config):
        self.limit = config.get("swarm_max_tokens", DEFAULT_TOKENS)
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError("swarm_max_tokens 应为正整数")
        self.used = 0
        self.lock = threading.Lock()

    def charge(self, usage):
        with self.lock:
            self.used += usage.get("input", 0) + usage.get("output", 0)

    def exhausted(self):
        with self.lock:
            return self.used >= self.limit


def settings(agent, role):
    config = getattr(agent, "config", {}).get("swarm_roles", {}).get(role, {})
    turns = config.get("max_turns", DEFAULT_TURNS[role])
    if type(turns) is not int or turns < 1:
        raise ValueError("角色 max_turns 应为正整数")
    return min(agent.max_steps or turns, turns), config.get("model")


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


def start(agent, args):
    from sevolo import swarm

    manager = agent.subagents
    if agent.shared_budget and agent.shared_budget.exhausted():
        return "共享 Token 预算已用完"
    if len(manager.active()) >= swarm.MAX_WORKERS:
        return "已达到并发上限，请等待已有任务"
    role = args.get("role", "explorer")
    task = args.get("task")
    if role not in DEFAULT_TURNS or not isinstance(task, str) or not task.strip():
        return "需要有效的 role 和非空 task"
    name = args.get("name") or f"{role}-{len(manager.items) + 1}"
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[\w.-]{1,64}", name)
        or name.lower() == "all"
    ):
        return "名称应为 1 至 64 个字母、数字、点、下划线或短横线，不能为 all"
    if manager.get(name):
        return "该名字已使用，请换名"
    paths = set()
    if role == "worker":
        raw = args.get("paths")
        if not isinstance(raw, list) or not raw:
            return "worker 需要 paths 指明可写文件"
        for p in raw:
            if (
                not isinstance(p, str)
                or not p.strip()
                or Path(p).is_absolute()
                or ".." in Path(p).parts
            ):
                return "paths 只接受工作区相对文件名"
            key = canonical(agent, p)
            if conflict(agent, key):
                return f"{p} 已被其他任务占用"
            paths.add(key)
    extra = {
        "worker": swarm.WORKER_SECTION,
        "explorer": swarm.EXPLORER_SECTION,
        "reviewer": swarm.REVIEWER_SECTION,
        "verifier": swarm.VERIFIER_SECTION,
    }[role]
    if paths:
        extra += (
            "\nUse edit/write only for these files: "
            + ", ".join(sorted(paths))
            + ". Bash is read-only."
        )
    sub = swarm.spawn(
        agent, name, task.strip(), extra, role=role, paths=frozenset(paths)
    )
    return f"已启动 {sub.name} [{role}]，最多 {sub.max_steps} 轮。继续处理独立工作，等待结果时使用 wait_agent。"


def wait(agent, args):
    manager = agent.subagents
    if "name" in args:
        item = manager.get(args["name"])
        if item is None:
            return "找不到指定子任务"
        batch = [item]
    else:
        batch = [s for s in manager.items if not s.reported]
    if not batch:
        return "没有待处理汇报"
    manager.wait(batch)
    reports = manager.collect_reports(batch, limit=MAX_OUTPUT // len(batch) - 1)
    return "\n".join(reports) or "已交付过汇报，可用 agent_status 查看"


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


def evidence(agent, args):
    sub = agent.subagents.get(args["name"])
    child = sub and sub.agent
    if not child:
        return "找不到已启动的子任务"
    lo, count = args["offset"], args["limit"]
    if any(type(v) is not int or v < 1 for v in (lo, count)):
        return "offset 和 limit 应为正整数"
    with child.evidence_lock:
        match = next(
            (
                digest
                for path, digest, start, end in reversed(child.evidence)
                if path == args["path"] and start <= lo and lo + count <= end
            ),
            None,
        )
    if not match:
        return "没有覆盖所选范围的子任务读取记录，请直接 read"
    call = {"path": args["path"], "offset": lo, "limit": count, "version": match}
    return agent.files.run("_evidence", call)

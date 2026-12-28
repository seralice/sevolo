"""Dispatch the tools contributed by the Swarm package."""

from sevolo.packages import swarm
from . import coordination


def dispatch(agent, name, args):
    if agent.config.get("swarm_legacy_tools") is True:
        if name == "swarm":
            return swarm.run(agent, args)
        if name == "agent_send":
            name = "send_message"
        if name == "agent_kill":
            target = str(args.get("name") or "").strip()
            reason = str(args.get("reason") or "主 Agent 终止")
            if target.lower() == "all":
                return f"已终止 {agent.subagents.kill_all(reason)} 个后台子 Agent"
            sub = agent.subagents.get(target)
            if not sub:
                return f"没有名叫 {target!r} 的子 Agent"
            return f"已终止 {target}" if sub.kill(reason) else f"{target} 已经结束"
    if name == "spawn_agent":
        return coordination.start(agent, args)
    if name == "wait_agent":
        return coordination.wait(agent, args)
    if name == "read_evidence":
        return coordination.evidence(agent, args)
    if name == "close_agent" and str(args.get("name", "")).strip().lower() == "all":
        return "close_agent 必须指定单个任务名"
    if name == "agent_status":
        ref = str(args.get("name") or "").strip()
        if ref:
            sub = agent.subagents.get(ref)
            return sub.view() if sub else f"没有名叫 {ref} 的子 Agent"
        return agent.subagents.board()
    if name == "send_message":
        sub = agent.subagents.get(str(args.get("name") or ""))
        if sub is None:
            return f"没有名叫 {args.get('name')!r} 的子 Agent，用 agent_status 查看"
        if not sub.send(str(args.get("message") or "")):
            return f"{sub.name} 已经结束（{sub.status}），收不到新指示；需要继续就重新派一个"
        return f"已把指示追加给 {sub.name}，它会在下一步收到"
    if name == "close_agent":
        target = str(args.get("name") or "").strip()
        sub = agent.subagents.get(target)
        if sub is None:
            return f"没有名叫 {target!r} 的子 Agent，用 agent_status 查看"
        if sub.done.is_set():
            return f"{sub.name} 已经结束（{sub.status}）"
        sub.stop_reason = "主 Agent 终止"
        sub.kill_event.set()
        return f"已通知 {sub.name} 停止，当前操作结束后回报"
    raise ValueError(f"未知协作工具 {name}")

from sevolo import ui
from sevolo.subagents import RUNNING, WAITING


def cmd_swarm(agent, arg):
    choices = {"auto": "auto", "on": True, "off": False}
    mode = arg.strip().lower() or ("off" if agent.swarm_mode == "auto" else "auto")
    if mode not in choices:
        ui.error("用法：/swarm auto | on | off")
        return
    agent.swarm_mode = choices[mode]
    if mode == "auto":
        ui.info("Swarm Auto：按需派发独立任务，子任务会额外消耗 Token")
    elif mode == "on":
        ui.info("Swarm 已开启，主 Agent 会评估并行调查和分工。/agents 查看，/send 纠偏，/kill 终止")
    else:
        ui.info("Swarm 模式：已关闭（派发工具已移除）")


# 后台子 Agent：查看、进入、追加指示、终止

def cmd_agents(agent, arg):
    subs = agent.subagents.items if agent.subagents else []
    if not subs:
        ui.info("还没有派发过子 Agent")
        return
    active = len(agent.subagents.active())
    usage = sum(s.tokens() for s in subs)
    ui.plain(f"本进程派发 {len(subs)} 个子 Agent，活跃 {active} 个，子任务共 {usage:,} Token")
    for s in subs:
        ui.plain(s.summary())
    ui.plain("/agent <名字> 查看详情并进入它的对话窗口；/kill <名字|all> 终止")


def cmd_agent(agent, arg):
    name = arg.strip()
    if not name:
        ui.error("用法：/agent <名字>")
        return
    sub = agent.subagents.get(name) if agent.subagents else None
    if sub is None:
        ui.error(f"没有名叫 {name} 的子 Agent，/agents 查看")
        return
    ui.plain(sub.view())
    repl = getattr(agent, "repl", None)
    if repl is None:
        ui.info("当前模式不支持进入子 Agent（只在交互模式下可以）")
    elif sub.status in (WAITING, RUNNING):
        repl.focus = sub
        ui.info(f"已进入 {sub.name} 的对话窗口：直接输入文字会发给它（下一步生效），/back 返回主 Agent")
    else:
        ui.info(f"{sub.name} 已经结束（{sub.status}），不能追加指示")


def cmd_back(agent, arg):
    repl = getattr(agent, "repl", None)
    if repl is None or repl.focus is None:
        ui.info("当前没有进入任何子 Agent")
        return
    name = repl.focus.name
    repl.focus = None
    ui.info(f"已返回主 Agent（离开 {name}）")


def cmd_send(agent, arg):
    name, _, message = arg.partition(" ")
    if not name or not message.strip():
        ui.error("用法：/send <名字> <指示>")
        return
    sub = agent.subagents.get(name) if agent.subagents else None
    if sub is None:
        ui.error(f"没有名叫 {name} 的子 Agent，/agents 查看")
    elif sub.send(message):
        ui.info(f"已发给 {sub.name}（下一步生效）：{message.strip()}")
    else:
        ui.error(f"{sub.name} 已经结束（{sub.status}），收不到指示")


def cmd_kill(agent, arg):
    name = arg.strip()
    if not name:
        ui.error("用法：/kill <名字|all>")
        return
    if name.lower() == "all":
        n = agent.subagents.kill_all("用户终止") if agent.subagents else 0
        ui.info(f"已终止 {n} 个子 Agent")
        return
    sub = agent.subagents.get(name) if agent.subagents else None
    if sub is None:
        ui.error(f"没有名叫 {name} 的子 Agent，/agents 查看")
    elif sub.kill("用户终止"):
        ui.info(f"正在终止 {sub.name}…（它会在当前步骤结束时停下并回报）")
    else:
        ui.info(f"{sub.name} 已经结束（{sub.status}）")


COMMANDS = {
    "swarm": (cmd_swarm, "协作策略：/swarm auto | on | off，不带参数在关闭和自动间切换"),
    "agents": (cmd_agents, "列出所有子 Agent 和进度"),
    "agent": (cmd_agent, "查看子 Agent 详情并进入它的对话窗口"),
    "back": (cmd_back, "离开子 Agent 对话窗口，返回主 Agent"),
    "send": (cmd_send, "给子 Agent 追加指示：/send 名字 指示"),
    "kill": (cmd_kill, "终止子 Agent：/kill 名字 | /kill all"),
}

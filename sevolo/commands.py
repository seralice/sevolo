"""斜杠命令：以 / 开头的输入不发给模型，由这里处理。每个命令是一个函数 fn(agent, arg)，arg 是命令后面的文字。"""
from sevolo import session as session_store
from sevolo import codex_memory, handbook, memory, snapshot, toolbox, ui
from sevolo.subagents import RUNNING, WAITING
from sevolo.providers import EFFORTS, PROVIDERS


# ↓ 示范：每个命令是一个函数 (agent, arg)，arg 是命令后面的文字

def cmd_help(agent, arg):
    for name, (_, desc) in COMMANDS.items():
        ui.plain(f"{name:<10}{desc}")


def cmd_check(agent, arg):
    if arg:
        ui.error("用 /check 做离线检查。在线验证请在终端运行 sevolo --self-check --live")
        return
    ok, detail = snapshot.self_check()
    (ui.info if ok else ui.error)(detail)


def cmd_tools(agent, arg):
    try:
        if arg:
            target, _, name = arg.partition(" ")
            dst = toolbox.move(agent.cwd, target, name.strip())
            ui.info(f"已移动到 {dst}，下次提问时生效")
            return
        for scope, folder in toolbox.directories(agent.cwd).items():
            items = toolbox.scripts(folder)
            ui.plain(f"{scope}  ·  {folder}  ·  {len(items)} 个工具")
            for path in items:
                ui.plain(f"  {path.name}")
        ui.info("/tools global 文件名  提升到全局    /tools project 文件名  移入当前项目")
    except FileExistsError:
        ui.error("目标已有同名文件，未覆盖")
    except (OSError, ValueError) as exc:
        ui.error(str(exc))


def cmd_system(agent, arg):
    ui.plain(agent.build_system())


def cmd_memory(agent, arg):
    """只由用户的斜杠命令保存或删除，模型只能提出候选。"""
    try:
        if not arg or arg == "list":
            state = "开启" if memory.external(agent.config) else "关闭"
            root = memory.project_root(agent.cwd)
            defaults = memory.global_guidance()
            selected = memory.guidance(root)
            ui.info(f"全局说明 {defaults[0] if defaults else '无'}")
            ui.info(f"项目说明 {selected[0] if selected else '无'} · Claude Code 自动记忆 {state}")
            if memory.external(agent.config):
                directory = memory.claude_directory(root, agent.config)
                ui.info(f"记忆目录 {directory}" if directory else "未找到当前项目的 Claude Code 记忆目录")
            if codex_memory.enabled(agent.config):
                directory = codex_memory.directory(agent.config)
                ui.info(f"Codex 自动记忆 开启 · {directory or '未找到可用记忆目录'}")
            else:
                ui.info("Codex 自动记忆 关闭")
            ui.info("/memory stats 查看项目和全局经验数量")
            ui.info("/memory compat claude|codex on|off")
            for scope, topic in memory.topics(agent.cwd):
                ui.plain(f"[{scope}] {topic}")
            if agent.pending_lesson:
                topic, text = agent.pending_lesson
                ui.plain(f"待确认 [{topic}] {text}")
                ui.info("/memory save project 或 /memory save global")
            ui.info("/memory add project 主题 内容 · /memory show|forget 范围 主题")
            return
        if arg in ("compat codex on", "compat codex off"):
            agent.config["codex_auto_memory"] = arg.endswith(" on")
            ui.info("已开启 Codex 自动记忆，只读加载偏好与相关项目经验" if codex_memory.enabled(agent.config)
                    else "已关闭 Codex 自动记忆，已有对话记录不变")
            return
        if arg in ("compat on", "compat off", "compat claude on", "compat claude off"):
            agent.config["claude_auto_memory"] = arg.endswith(" on")
            ui.info("已开启 Claude Code 自动记忆，只读加载当前项目的索引与相关主题" if memory.external(agent.config)
                    else "已关闭 Claude Code 自动记忆，全局和项目说明及已有对话记录不变")
            return
        action, _, rest = arg.partition(" ")
        scope, _, details = rest.strip().partition(" ")
        topic, _, text = details.strip().partition(" ")
        if action == "show" and topic and not text:
            ui.plain(memory.read(memory.path_for(agent.cwd, scope, topic)))
            return
        if arg == "stats":
            counts = {scope: 0 for scope in memory.SCOPES}
            for item_scope, _ in memory.topics(agent.cwd):
                counts[item_scope] = counts.get(item_scope, 0) + 1
            ui.plain(f"项目 {counts['project']} · 全局 {counts['global']}")
            return
        if agent.plan_mode:
            raise ValueError("Plan 模式下不能写入或删除经验")
        if action == "forget" and topic and not text:
            memory.forget(agent.cwd, scope, topic)
            ui.info(f"已删除 [{scope}] {topic}")
            return
        if action == "save" and scope in memory.SCOPES and not details:
            if not agent.pending_lesson:
                raise ValueError("没有待确认的经验")
            topic, text = agent.pending_lesson
        elif action != "add" or not text:
            raise ValueError("用 /memory 查看操作，主题中的空格请用连字符代替")
        memory.save(agent.cwd, scope, topic, text)
        if action == "save":
            agent.pending_lesson = None
        ui.info(f"已保存 [{scope}] {topic}，从下一轮任务开始匹配")
    except (ValueError, OSError) as exc:
        ui.error(str(exc))


def cmd_guide(agent, arg):
    if not arg:
        for name, description in handbook.GUIDES.items():
            ui.plain(f"/guide {name}  {description}")
        return
    try:
        ui.plain(handbook.read(arg))
    except (ValueError, OSError) as exc:
        ui.error(str(exc))


def cmd_think(agent, arg):
    ui.show_thinking()


def cmd_extensions(agent, arg):
    from sevolo.config import search_dirs
    agent.load_extensions()
    for level, f in agent.loaded_extensions:
        ui.plain(f"{level:<4}{f.as_posix()}")
    ext_global, ext_project = search_dirs(agent.cwd, "extensions")
    ui.info(f"全局目录 {ext_global.as_posix()}（任何目录都加载）；项目目录 {ext_project.as_posix()}（只有这里加载）")


def cmd_exit(agent, arg):
    raise SystemExit


# 切换模型 / 协议、查看用量、清空上下文

def cmd_model(agent, arg):
    # 不带参数时显示当前协议和模型，否则切换模型
    if not arg:
        ui.info(f"当前协议为: {agent.config['api']} 当前模型为: {agent.config['model']}")
    else:
        agent.switch_model(model = arg)
        ui.info(f"切换成功! 当前协议为: {agent.config['api']} 当前模型为: {agent.config['model']}")



def cmd_api(agent, arg):
    # 切换协议，保留历史（内部消息格式与协议无关）
    if arg not in PROVIDERS:
        ui.error(f"不支持的协议，请在 {' / '.join(PROVIDERS)} 中选择")
    else:
        agent.switch_model(api=arg)
        ui.info(f"已切换协议为：{arg}")


def cmd_effort(agent, arg):
    # 不带参数时显示当前档位；default 表示不发这个参数，用模型自己的默认值
    level = arg.strip().lower()
    if not level:
        ui.info(f"当前思考强度：{agent.config.get('effort') or 'default'}（可选 {' / '.join(EFFORTS)} / default）")
    elif level not in EFFORTS + ("default",):
        ui.error(f"不支持的思考强度，请在 {' / '.join(EFFORTS)} / default 中选择")
    else:
        agent.switch_model(effort=level)
        ui.info(f"思考强度已设为：{level}")


def cmd_usage(agent, arg):
    u = agent.usage
    ui.info(f"输入: {ui.k(u['input'])} | 输出: {ui.k(u['output'])} | 缓存读: {ui.k(u['cache_read'])}")


def cmd_new(agent, arg):
    """新开一个会话，而不是清空内存继续写同一个文件——旧会话要能 /resume 回来。"""
    agent.pending_lesson = None
    agent.messages.clear()
    if agent.tool_view:
        agent.tool_view.clear()
    agent.context_tokens = 0
    agent.usage = {k: 0 for k in agent.usage}
    agent.files.seen.clear()
    agent.session = session_store.create(agent.cwd, agent.config["api"], agent.config["model"])
    repl = getattr(agent, "repl", None)
    if repl:
        repl.show_welcome = True
    else:
        ui.info("已新开会话，原会话仍可用 /resume 找回")


def cmd_session(agent, arg):
    if agent.session is None:
        ui.info("当前会话没有落盘（测试模式或子 Agent）")
        return
    meta = agent.session.meta
    ui.plain(f"会话：{agent.session.id}")
    ui.plain(f"目录：{agent.session.folder.as_posix()}")
    ui.plain(f"创建：{meta.get('created', '-')}    更新：{meta.get('updated', '-')}")
    ui.plain(f"消息：{len(agent.messages)} 条    模型：{agent.config['api']} · {agent.config['model']}")
    ui.info("/resume 列出最近的会话，/resume <序号|id> 恢复")


def cmd_resume(agent, arg):
    target = arg.strip()
    repl = getattr(agent, "repl", None)
    if not target and repl:
        repl.pick_session(session_store.list_recent(session_store.MAX_KEEP))
        return
    recent = session_store.list_recent()
    if not target:
        if not recent:
            ui.info("还没有保存过会话")
            return
        for i, meta in enumerate(recent, 1):
            current = "  ← 当前" if agent.session and meta.get("id") == agent.session.id else ""
            ui.plain(f"{i:>2}. {meta.get('id', '?')}  {meta.get('updated', '')}  "
                     f"{meta.get('count', 0)} 条  {meta.get('title', '')}{current}")
        ui.info("用法：/resume <序号|id 前缀>")
        return

    sid = recent[int(target) - 1]["id"] if target.isdigit() and 0 < int(target) <= len(recent) else target
    if agent.session and agent.session.id == sid:
        ui.info("已经是当前会话了")
        return
    loaded = session_store.load(sid)
    if loaded is None:
        # 前缀可能撞到好几个（同一秒前后开的两场），这时把候选列出来，比只说"找不到"有用
        matches = [m for m in recent if str(m.get("id", "")).startswith(target)]
        if len(matches) > 1:
            ui.error(f"{target} 匹配到 {len(matches)} 个会话，写长一点：")
            for m in matches:
                ui.plain(f"  {m['id']}  {m.get('title', '')}")
        else:
            ui.error(f"找不到会话 {target}（/resume 可查看列表）")
        return
    if agent.session:
        agent.save_session()  # 先把当前会话存好再切走
    agent.resume_session(loaded)
    agent.pending_lesson = None
    if agent.tool_view:
        agent.tool_view.clear()
    if repl:
        repl.replay(loaded.messages)
    else:
        ui.info(f"已恢复会话 {loaded.id}（{len(agent.messages)} 条消息）")
    if loaded.meta.get("cwd") and str(agent.cwd) != loaded.meta["cwd"]:
        ui.info(f"注意：原会话在 {loaded.meta['cwd']} 打开，当前目录是 {agent.cwd}，bash 仍在当前目录执行")


# 运行时开关：/plan、/swarm。不带参数时切换，on / off 显式设置

def _toggle(arg):
    """只认 on / off；不认识的写法返回 None。"""
    return {"on": True, "off": False}.get(arg.strip().lower())


def cmd_plan(agent, arg):
    want = _toggle(arg) if arg else (not agent.plan_mode)
    if want is None:
        ui.error("用法：/plan on | /plan off（不带参数则切换）")
        return
    agent.plan_mode = want
    if want:
        ui.info("计划模式：已开启（只调研不改文件，bash 只放行只读命令）")
    else:
        ui.info("计划模式：已关闭（命令恢复正常执行）")


def cmd_swarm(agent, arg):
    want = _toggle(arg) if arg else (not agent.swarm_mode)
    if want is None:
        ui.error("用法：/swarm on | /swarm off（不带参数则切换）")
        return
    agent.swarm_mode = want
    if want:
        ui.info("Swarm 已开启，主 Agent 会评估并行调查和分工。/agents 查看，/send 纠偏，/kill 终止")
    else:
        ui.info("Swarm 模式：已关闭（派发工具已移除）")


# 后台子 Agent：查看、进入、追加指示、终止

def cmd_agents(agent, arg):
    subs = agent.subagents.items if agent.subagents else []
    if not subs:
        ui.info("还没有派发过子 Agent（先 /swarm on，再让它把任务拆开）")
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


# 自举自救：快照、回滚

def cmd_snapshot(agent, arg):
    try:
        meta = snapshot.create("manual")
    except Exception as e:
        ui.error(f"快照失败：{e!r}")
        return
    ui.info(f"已快照：{meta['id']}（{meta['files']} 个文件）")


def cmd_rollback(agent, arg):
    target = arg.strip()
    if not target:
        for meta in snapshot.list_all():
            ui.plain(f"{meta['id']}  {meta['created']}  {meta['files']} 个文件  [{meta['tag']}]")
        ui.plain(f"上一份已验证快照：{snapshot.last_good() or '（还没有）'}")
        ui.info("用法：/rollback <id> 恢复（只动 sevolo 包，当前进程不受影响，重启后生效）")
        return
    try:
        snapshot.restore(target)
    except Exception as e:
        ui.error(f"恢复失败：{e!r}")
        return
    ui.info(f"已恢复 {target}：当前进程还在用旧模块，重启 sevolo 后生效")


# 命令名 → (处理函数, 说明)
COMMANDS = {
    "/help": (cmd_help, "显示所有命令"),
    "/model": (cmd_model, "查看或切换模型，例：/model gpt-4o"),
    "/api": (cmd_api, "切换协议：chat / responses / anthropic"),
    "/effort": (cmd_effort, "思考强度：none / low / medium / high / xhigh / max / default"),
    "/usage": (cmd_usage, "查看本次会话的 token 和缓存统计"),
    "/new": (cmd_new, "新开一个会话，旧会话保留可用 /resume 找回"),
    "/session": (cmd_session, "当前会话的 id、路径和消息数"),
    "/resume": (cmd_resume, "列出或恢复之前的会话：/resume <序号|id>"),
    "/memory": (cmd_memory, "管理全局和项目经验 · 兼容 Claude Code 和 Codex 自动记忆"),
    "/guide": (cmd_guide, "查看开发手册目录或 /guide verification"),
    "/system": (cmd_system, "查看当前的系统提示词"),
    "/tools": (cmd_tools, "查看或迁移工具 · /tools global|project 文件名"),
    "/check": (cmd_check, "离线检查启动、模型工具调用与 Bash"),
    "/extensions": (cmd_extensions, "列出已加载的扩展和它们来自哪一级"),
    "/think": (cmd_think, "查看上一次的完整思考内容（也可以按 Ctrl+O）"),
    "/plan": (cmd_plan, "计划模式开关：/plan on | /plan off，不带参数则切换"),
    "/swarm": (cmd_swarm, "Swarm 模式开关：/swarm on | /swarm off，不带参数则切换"),
    "/agents": (cmd_agents, "列出所有子 Agent 和进度"),
    "/agent": (cmd_agent, "查看子 Agent 详情并进入它的对话窗口"),
    "/back": (cmd_back, "离开子 Agent 对话窗口，返回主 Agent"),
    "/send": (cmd_send, "给子 Agent 追加指示：/send 名字 指示"),
    "/kill": (cmd_kill, "终止子 Agent：/kill 名字 | /kill all"),
    "/snapshot": (cmd_snapshot, "给 sevolo 源码拍一份快照"),
    "/rollback": (cmd_rollback, "列出快照，或 /rollback <id> 恢复"),
    "/exit": (cmd_exit, "退出"),
}


def run_command(agent, line):
    name, _, arg = line.partition(" ")
    if name == "/clear":  # 兼容旧命令，帮助和补全只展示 /new
        name = "/new"
    if name not in COMMANDS:
        ui.error(f"未知命令 {name}，输入 /help 查看")
        return
    COMMANDS[name][0](agent, arg.strip())

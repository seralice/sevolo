from sevolo import codex_memory, ui
from sevolo.packages import memory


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

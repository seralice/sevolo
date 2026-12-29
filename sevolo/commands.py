"""斜杠命令：以 / 开头的输入不发给模型，由这里处理。每个命令是一个函数 fn(agent, arg)，arg 是命令后面的文字。"""
from sevolo import session as session_store
from sevolo import handbook, memory as memory, runtime_cli, snapshot, toolbox, ui
from sevolo.packages.memory.commands import cmd_memory  # compatibility
from sevolo.packages.swarm.commands import COMMANDS as _swarm_commands
from sevolo.providers import EFFORTS, PROVIDERS


def __getattr__(name):
    """兼容直接导入旧版命令函数的调用方。"""
    if name.startswith("cmd_") and name[4:] in _swarm_commands:
        return _swarm_commands[name[4:]][0]
    raise AttributeError(name)


def cmd_help(agent, arg):
    for name, (_, desc) in available(agent).items():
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
    ui.info(f"全局目录 {ext_global.as_posix()}（任何目录都加载）；项目目录 {ext_project.as_posix()}（须在用户配置中核准路径与摘要）")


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
    choices = agent.kernel.providers() if hasattr(agent, "kernel") else PROVIDERS
    if not arg:
        ui.info("可用协议 " + " / ".join(choices))
    elif arg not in choices:
        ui.error(f"不支持的协议，请在 {' / '.join(choices)} 中选择")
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
def available(agent):
    kernel = getattr(agent, "kernel", None)
    if kernel is not None:
        return {**COMMANDS, **kernel.commands()}
    # Older embedders pass a minimal agent to the command helpers.
    return {**COMMANDS, "/memory": (cmd_memory, "管理经验"),
            **{"/" + name: entry for name, entry in _swarm_commands.items()}}


def change_package(action):
    from sevolo import plugin_cli

    def command(agent, arg):
        try:
            if action == "reload":
                agent.kernel.reload()
                ui.info("已刷新扩展和插件")
            else:
                args = arg.split(maxsplit=1) if action == "deps" else arg.split()
                if action == "install" and arg.strip():
                    args = [arg.strip()]
                plugin_cli.operate(agent.kernel, action, args)
        except (Exception, SystemExit) as exc:
            ui.error(f"插件操作失败 {exc!r}")
    return command


COMMANDS = {
    "/grant": (change_package("grant"), "授权 /grant 包名@指纹 权限"),
    "/revoke": (change_package("revoke"), "撤销 /revoke 包名 [权限]"),
    "/deps": (change_package("deps"), "准备插件依赖 /deps 包名@指纹 [本地目录]"),
    "/install": (change_package("install"), "安装 本地目录 或 github:作者/仓库[@ref]，等待审查"),
    "/update": (change_package("update"), "获取新版本 /update 包名 [ref]"),
    "/remove": (change_package("remove"), "移除未使用的下载版本 /remove 包名@指纹"),
    "/versions": (change_package("versions"), "查看各版本 /versions [包名]"),
    "/plugin-rollback": (change_package("rollback"), "切回上次核准的包版本"),
    "/packages": (change_package("list"), "查看内置包和本地插件的来源及指纹"),
    "/enable": (change_package("enable"), "启用内置包或已审查的本地包"),
    "/disable": (change_package("disable"), "停用包，临时操作加 --session"),
    "/reload": (change_package("reload"), "刷新扩展和已授权的本地包"),
    "/help": (cmd_help, "显示所有命令"),
    "/model": (cmd_model, "查看或切换模型，例：/model gpt-4o"),
    "/api": (cmd_api, "查看或切换已启用的协议，例：/api chat"),
    "/effort": (cmd_effort, "思考强度：none / low / medium / high / xhigh / max / default"),
    "/tasks": (runtime_cli.command("tasks"), "查看任务、子任务和状态"),
    "/events": (runtime_cli.command("events"), "查看运行事件，可加 --task 任务ID 或 --after 序号"),
    "/stats": (runtime_cli.command("stats"), "统计调用、Token 和耗时，可加 --task 任务ID"),
    "/usage": (cmd_usage, "查看本次会话的 token 和缓存统计"),
    "/new": (cmd_new, "新开一个会话，旧会话保留可用 /resume 找回"),
    "/session": (cmd_session, "当前会话的 id、路径和消息数"),
    "/resume": (cmd_resume, "列出或恢复之前的会话：/resume <序号|id>"),
    "/guide": (cmd_guide, "查看开发手册目录或 /guide verification"),
    "/system": (cmd_system, "查看当前的系统提示词"),
    "/tools": (cmd_tools, "查看或迁移工具 · /tools global|project 文件名"),
    "/check": (cmd_check, "离线检查启动、模型工具调用与 Bash"),
    "/extensions": (cmd_extensions, "列出已加载的扩展和它们来自哪一级"),
    "/think": (cmd_think, "查看上一次的完整思考内容（也可以按 Ctrl+O）"),
    "/plan": (cmd_plan, "计划模式开关：/plan on | /plan off，不带参数则切换"),
    "/snapshot": (cmd_snapshot, "给 sevolo 源码拍一份快照"),
    "/rollback": (cmd_rollback, "列出快照，或 /rollback <id> 恢复"),
    "/exit": (cmd_exit, "退出"),
}


def run_command(agent, line):
    name, _, arg = line.partition(" ")
    if name == "/clear":  # 兼容旧命令，帮助和补全只展示 /new
        name = "/new"
    commands = available(agent)
    if name not in commands:
        ui.error(f"未知命令 {name}，输入 /help 查看")
        return
    commands[name][0](agent, arg.strip())

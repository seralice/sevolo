"""命令行入口：sevolo 进入交互模式；sevolo "任务" 只执行一个任务就退出。在哪个目录启动，就在哪个目录干活。"""
import sys
import time
from pathlib import Path

from sevolo import session as session_store
from sevolo import runtime, snapshot, ui
from sevolo.agent import MAX_STEPS, Agent
from sevolo.commands import run_command
from sevolo.providers import PROVIDERS
from sevolo.config import ConfigError, HOME_DIR, load_config

GUARD = None  # main() 里建：任务前拍快照，任务后自检，改坏了自动回滚


def run_one(agent, task):
    """跑一个任务。task 为 None 表示只投递后台子 Agent 的汇报（见 repl.start_task 的自动续轮）。"""
    with runtime.task_scope(agent, task) as current:
        return _run_one(agent, task, current)


def _run_one(agent, task, current):
    ok = False
    if task is not None:
        agent.pending_lesson = None
    before, start = dict(agent.usage), time.monotonic()
    if GUARD is not None:
        GUARD.task_started()
        agent.snapshot_ready = bool(GUARD.before)
        current.emit("snapshot.created" if agent.snapshot_ready else "snapshot.failed")
    try:
        answer = agent.run_task(task)
        if task is not None:
            ui.answer(answer, streamed=agent.last_answer_streamed)
        ok = True
    except KeyboardInterrupt:
        current.outcome = "cancelled"
        agent.close_dangling_calls()
        ui.error("已中断")
    except Exception as e:
        current.outcome = "failed"
        agent.close_dangling_calls()
        ui.error(f"出错：{e!r}")
    finally:
        if GUARD is not None:
            with runtime.operation(current, "guard") as check:
                if not GUARD.task_finished():
                    current.outcome = check["status"] = "failed"
                    ok = False
    if ok and task is not None:
        agent.emit("task_complete", answer)
    ui.status({key: agent.usage[key] - before[key] for key in before}, time.monotonic() - start, agent.config["model"])
    return ok


def main():
    args = sys.argv[1:]
    swarm_flag = args[0] if args and args[0] in ("--swarm", "--no-swarm") else None
    if swarm_flag:
        args = args[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    try:
        config = load_config()
    except ConfigError as exc:
        sys.exit(str(exc))
    if config["api"] in PROVIDERS and not config["api_key"] and not args and sys.stdin.isatty() and sys.stderr.isatty():
        from sevolo.setup import wizard
        config = wizard()
        if config is None:
            return
    if config["api"] in PROVIDERS and not config["api_key"]:
        sys.exit("没有配置 API key：运行 sevolo init，或设置环境变量 SEVOLO_API_KEY")
    for d in ["tools", "extensions"]:
        (HOME_DIR / d).mkdir(parents=True, exist_ok=True)

    global GUARD
    GUARD = snapshot.Guard(ui)

    try:
        agent = Agent(config, Path.cwd(), restore_plugins=True)
    except ValueError as exc:
        sys.exit(str(exc))
    if swarm_flag == "--swarm":
        agent.kernel.enable("swarm")
        agent.swarm_mode = True
    elif swarm_flag == "--no-swarm":
        agent.swarm_mode = False
    # 每个进程开一个新会话：/clear 和下次启动都换 id，旧会话不会被覆盖
    agent.session = session_store.create(Path.cwd(), config["api"], config["model"])
    try:
        session_store.prune()
    except Exception:
        pass
    try:
        run_session(agent, config, args)
    finally:
        agent.kernel.close()
        agent.mcp.close()


def run_session(agent, config, args):
    reserved = {name for ctx in agent.kernel.plugins.values() for name in ctx.tools}
    if not config.get("safe_mode"):
        agent.mcp.load_from_config(config.get("mcp_servers", {}), reserved_names=reserved)
    agent.load_extensions()
    agent.emit("session_start")

    if args or not sys.stdin.isatty():
        agent.max_steps = MAX_STEPS  # 无人值守：没人按 Ctrl+C，要有步数上限
    if args:
        run_one(agent, " ".join(args))
        return

    if sys.stdin.isatty():
        agent.interactive = True
        try:
            agent.kernel.run_ui(config.get("ui", "terminal"), run_one)
        except (ValueError, PermissionError) as exc:
            sys.exit(str(exc))
    else:
        ui.banner(agent)
        read_piped(agent)


def read_piped(agent):
    """输入被管道重定向时（如测试）没有终端，用不了输入框，一行一行读。"""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        ui.user(line)
        if not line.startswith("/"):
            run_one(agent, line)
            continue
        try:
            run_command(agent, line)
        except SystemExit:
            break


if __name__ == "__main__":
    main()

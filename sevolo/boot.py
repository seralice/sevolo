"""启动器：import 之前先自检；起不来就用上一份"已验证"的快照恢复，再启动。

入口指向这里而不是 cli：如果 agent.py 之类被改坏了，`from sevolo.cli import main`
会在入口 import 阶段就抛异常，那时连"回滚"的代码都还没机会跑。boot 只依赖标准库
（snapshot 是延迟导入的），所以只要 boot.py 自己没坏，就总有一次自救的机会。

    sevolo                 正常启动（启动前自检，失败自动回滚）
    sevolo init            交互配置向导
    sevolo doctor          离线诊断
    sevolo --self-check    离线自检，追加 --live 使用真实模型
    sevolo --rollback      列出快照
    sevolo --rollback <id> 恢复指定快照，然后退出
    sevolo --no-recover    自检失败时不要自动回滚（调试用）
"""
import sys



def _log(message):
    print(message, file=sys.stderr)


def _check():
    from sevolo import snapshot
    return snapshot.self_check()


def main():
    # Keep Chinese CLI output readable through pwsh and Git Bash pipes even on a Windows installation with a legacy code page.
    if sys.platform == "win32":
        import os
        if not os.getenv("PYTHONIOENCODING"):
            for stream in (sys.stdin, sys.stdout, sys.stderr):
                if hasattr(stream, "reconfigure") and not stream.isatty():
                    stream.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    if args == ["--version"]:
        from sevolo import __version__
        print(f"sevolo {__version__}")
        return
    if args in (["--help"], ["-h"]):
        print("用法：sevolo [--swarm | --no-swarm] [任务] | init | doctor | plugin --help | --version | --self-check [--live] | --verify-self")
        print("默认 Build + Swarm Auto，--swarm 鼓励并行，--no-swarm 禁止派发")
        print("管理：sevolo install | update | list | inspect | enable | call | config | sandbox，详见 plugin --help")
        print("运行记录：sevolo tasks | events | stats，可加 --session 会话ID 或 --task 任务ID")
        print("自动化：sevolo --help --json。任务以命令名开头时用 sevolo -- 任务。")
        print("恢复：sevolo --rollback [快照 ID] | --no-recover")
        print("交互模式输入 /help 查看命令。--live 会调用真实模型，可能计费。")
        return

    if args and args[0] != "--" and ("--json" in args or args[0] in (
        "plugin", "plugins", "list", "versions", "install", "update", "inspect", "enable",
        "disable", "grant", "revoke", "deps", "rollback", "remove", "config", "tools", "call",
        "tasks", "events", "stats", "sandbox", "--json", "--help", "-h",
    )):
        from sevolo import management
        raise SystemExit(management.main(args))

    if args[:1] in (["init"], ["doctor"]):
        if len(args) != 1:
            raise SystemExit(f"用法：sevolo {args[0]}")
        from sevolo import setup
        if args == ["init"]:
            raise SystemExit(0 if setup.wizard() is not None else 1)
        raise SystemExit(setup.doctor())

    from sevolo import snapshot

    if args[:1] == ["--verify-self"]:
        if len(args) != 1:
            raise SystemExit("用法：python -m sevolo --verify-self")
        ok, detail = snapshot.verify_self()
        print(detail)
        raise SystemExit(0 if ok else 1)

    if args[:1] == ["--self-check"]:
        if args[1:] not in ([], ["--live"]):
            raise SystemExit("用法：sevolo --self-check [--live]")
        live = "--live" in args
        ok, detail = snapshot.self_check(timeout=90 if live else 30, live=live)
        print(detail)
        raise SystemExit(0 if ok else 1)

    if args[:1] != ["--"] and "--rollback" in args:
        index = args.index("--rollback")
        target = args[index + 1] if len(args) > index + 1 else None
        if not target:
            for meta in snapshot.list_all():
                _log(f"{meta['id']}  {meta['created']}  {meta['files']} 个文件  [{meta['tag']}]")
            last = snapshot.last_good()
            _log(f"上一份已验证快照：{last or '（还没有）'}")
            return
        snapshot.restore(target)
        _log(f"已恢复快照 {target}，重新启动即可")
        return

    ok, detail = _check()
    if not ok:
        _log("[启动自检失败] 启动或命令执行失败：")
        for line in detail.splitlines()[-12:]:
            _log("  " + line)
        last = snapshot.last_good()
        if last and "--no-recover" not in args:
            try:
                ok, detail = snapshot.recover(last)
                if not ok:
                    _log(detail)
            except Exception as e:
                _log(f"自动恢复失败：{e!r}")
        if not ok:
            _log("仍然无法启动。手动恢复：sevolo --rollback <id>，或在源码根目录运行 python rescue.py")
            raise SystemExit(1)
        _log("恢复成功。")

    # 任务参数里的 --no-recover 不要传给 cli（它不是任务的一部分）
    sys.argv = [sys.argv[0], *[a for a in args if a not in ("--no-recover",)]]

    try:
        snapshot.mark_good()  # 记下"这份源码能启动"，下次崩了回滚到这里
    except Exception as e:
        _log(f"[快照记录失败，不影响启动] {e!r}")

    from sevolo.cli import main as cli_main
    cli_main()

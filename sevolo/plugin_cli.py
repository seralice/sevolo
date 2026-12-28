"""Shared management operations for the terminal and the offline-capable CLI."""

from contextlib import contextmanager

from sevolo import config, plugin_store as store, ui

USAGE = """用法：sevolo plugin 操作 [参数]
  list | versions [包名]      查看来源、版本、提交和启用指纹
  install 目录               仅复制清单声明的本地文件
  install github:作者/仓库[/子目录][@ref]    下载并校验，等待审查
  update 包名 [ref]          并排下载新版本，默认取 GitHub HEAD
  deps 包名@指纹 [本地目录]   从 PyPI 或本地校验并缓存锁定的纯 Python 依赖
  grant 包名@指纹 权限        仅在当前项目授权该版本
  revoke 包名 [权限]          撤销当前项目的一项或全部权限
  enable 包名@指纹           审查后启用此版本并记住选择
  disable 包名               停用并取消下次自动加载
  rollback 包名              切回上次核准的版本
  remove 包名@指纹           移除未使用的下载版本"""


class Usage(ValueError):
    pass


def describe(pkg, origin=None, status="待核对"):
    source = f" · {origin['repo']}@{origin['commit']}" if origin else ""
    mode = (
        f"沙箱 · {len(pkg.files)} 个文件 · {len(pkg.dependencies)} 个依赖"
        if pkg.api == 2
        else "主进程 · 完整权限"
    )
    ui.plain(f"{pkg.name}@{pkg.digest[:16]} · {pkg.version} · {mode} · {status}{source} · {pkg.path}")


def show(kernel, name=None, *, saved_only=False):
    records = store.records(kernel.agent.cwd)
    for key in kernel.builtins:
        if not name or name == key:
            saved = records.get(key, (None, {}))[1].get("enabled", True)
            enabled = saved if saved_only else key in kernel.plugins
            status = "已启用" if enabled else "已停用"
            if saved != enabled:
                status += " · 下次启用" if saved else " · 下次停用"
            ui.plain(f"{key} · 内置 · {status}")
    found = kernel.discover()
    origins = {p.path: info for p, info in store.installed()}
    for key, active in kernel.sources.items():
        if (not name or key == name) and active not in found.get(key, ()):
            describe(active, status="仍在运行，磁盘版本已变化")
    for key, versions in found.items():
        if name and key != name:
            continue
        state = records.get(key, (None, {}))[1]
        for pkg in versions:
            status = "已启用" if kernel.sources.get(key) == pkg else "待核对"
            if state.get("enabled") and store.matches(pkg, state.get("current")):
                status = "已启用 · 下次加载" if status == "已启用" else "已记录 · 下次加载"
            elif store.matches(pkg, state.get("previous")):
                status = "可回滚"
            describe(pkg, origins.get(pkg.path), status)
            if pkg.permissions:
                from sevolo.plugin_access import granted

                allowed = granted(kernel.agent.cwd, pkg)
                for rule in pkg.permissions:
                    warning = "（可调用包括 Bash 在内的 Agent 工具）" if rule == "agent-tools" else ""
                    if rule.startswith("model:"):
                        warning = "（可能计费）"
                    ui.plain(("已授权 " if rule in allowed else "待授权 ") + rule + warning)
    ui.info(
        "主进程插件具有全部用户权限。沙箱插件接收调用参数。审查代码后用 /enable 包名@指纹 启用，临时使用加 --session。"
    )


@contextmanager
def mutation_lock():
    from filelock import FileLock, Timeout

    config.HOME_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with FileLock(config.HOME_DIR / "management.lock", timeout=10):
            yield
    except Timeout:
        raise ValueError("其他管理操作正在进行，请稍后重试") from None


def operate(kernel, action, args, *, saved_only=False):
    if action in ("list", "versions"):
        return operate_locked(kernel, action, args, saved_only=saved_only)
    with mutation_lock():
        return operate_locked(kernel, action, args, saved_only=saved_only)


def operate_locked(kernel, action, args, *, saved_only):
    if action in ("list", "versions") and len(args) <= 1:
        return show(kernel, args[0] if args else None, saved_only=saved_only)
    if action == "grant" and len(args) == 2:
        from sevolo.plugin_access import grant

        grant(kernel.agent.cwd, kernel.resolve(args[0]), args[1])
        ui.info("已在当前项目授权 " + args[1])
        return
    if action == "revoke" and len(args) in (1, 2):
        from sevolo.plugin_access import revoke

        revoke(kernel.agent.cwd, *args)
        ui.info("已撤销当前项目授权")
        return
    if action == "deps" and len(args) in (1, 2):
        from sevolo.plugin_deps import load

        pkg = kernel.resolve(args[0])
        wheels = load(pkg, prepare=True, directory=args[1] if len(args) == 2 else None)
        ui.info(f"已校验 {len(wheels)} 个依赖，未执行插件")
        return {"verified": len(wheels)}
    if action in ("enable", "disable") and (len(args) == 1 or len(args) == 2 and args[1] == "--session"):
        persistent = len(args) == 1
        if action == "enable":
            kernel.enable(args[0], persist=persistent)
            ui.info(f"已启用 {args[0]}")
        else:
            kernel.disable(args[0], persist=persistent)
            ui.info(f"已停用 {args[0]}")
        return
    if action == "rollback" and len(args) == 1:
        kernel.rollback(args[0])
        ui.info(f"已切回 {args[0]} 上一版本")
        return
    if action == "remove" and len(args) == 1:
        store.remove(kernel.agent.cwd, args[0], kernel.sources)
        ui.info(f"已移除 {args[0]}")
        return
    if action == "install" and len(args) == 1:
        pkg = store.install(args[0])
    elif action == "update" and len(args) in (1, 2):
        pkg = store.update(*args)
    else:
        raise Usage(USAGE)
    describe(pkg, next(info for p, info in store.installed() if p == pkg), "已下载，启用状态未变")
    if pkg.permissions:
        ui.info(f"用 sevolo plugin versions {pkg.name} 查看申请的权限。启用不会自动授权。")
    if pkg.dependencies:
        ui.info(f"审查依赖后运行 sevolo plugin deps {pkg.name}@{pkg.digest[:16]}")
    ui.info(f"审查代码后运行 sevolo plugin enable {pkg.name}@{pkg.digest[:16]}")
    return pkg

"""Noninteractive command boundary. Keep model startup and recovery independent."""

import contextlib
import json
import os
from pathlib import Path
import sys

from sevolo import config, plugin_cli, plugin_store as store, runtime_cli

COMMANDS = {
    **runtime_cli.COMMANDS,
    "list": "[包名]",
    "versions": "[包名]",
    "inspect": "包名@指纹",
    "install": "目录 | github:作者/仓库[/子目录][@ref]",
    "update": "包名 [ref]",
    "deps": "包名@指纹 [本地目录]",
    "enable": "包名@指纹 | 内置包名",
    "disable": "包名",
    "grant": "包名@指纹 权限",
    "revoke": "包名 [权限]",
    "rollback": "包名",
    "remove": "包名@指纹",
    "tools": "已启用的沙箱包名@指纹",
    "call": "已启用的沙箱包名@指纹 工具名 JSON对象或-",
    "config": "show | set 字段 值 | unset 字段",
    "sandbox": "",
}
FIELDS = ("api", "model", "ui", "effort", "safe_mode")


Usage = plugin_cli.Usage


def _config(args):
    from sevolo import setup
    from sevolo.providers import EFFORTS

    with plugin_cli.mutation_lock():
        saved = config.read_config()
        if args not in ([], ["show"]):
            if (len(args), args[0]) not in ((3, "set"), (2, "unset")) or args[1] not in FIELDS:
                raise Usage("支持 config show、set 或 unset，字段限 " + ", ".join(FIELDS))
            field = args[1]
            if args[0] == "unset":
                saved.pop(field, None)
            else:
                value = args[2].strip()
                options = {
                    "api": setup.protocols(),
                    "effort": EFFORTS,
                    "ui": ("terminal", *store.registrations(Path.cwd(), "frontends")),
                    "safe_mode": ("true", "false"),
                }
                if (
                    not value
                    or not value.isprintable()
                    or len(value) > 256
                    or value not in options.get(field, (value,))
                ):
                    raise Usage("字段值无效，请核对可用协议、界面或配置值")
                saved[field] = (value == "true") if field == "safe_mode" else value
            config.resolve_config(saved)
            setup._save(saved)
        effective = config.resolve_config(saved)
        result = {k: effective.get(k) for k in FIELDS}
        result.update(
            ui=effective.get("ui", "terminal"),
            safe_mode=effective.get("safe_mode", False),
            key_configured=bool(effective.get("api_key")),
            endpoint_configured=bool(effective.get("base_url")),
            environment=[k for k in FIELDS if os.getenv("SEVOLO_" + k.upper())],
        )
        return result


def _describe(pkg, cwd, records, origins):
    from sevolo.plugin_access import granted

    _, state = records.get(pkg.name, (None, {}))
    current = store.matches(pkg, state.get("current"))
    return dict(
        name=pkg.name,
        version=pkg.version,
        api=pkg.api,
        ref=f"{pkg.name}@{pkg.digest[:16]}",
        digest=pkg.digest,
        path=str(pkg.path),
        origin=origins.get(pkg.path),
        enabled=bool(current and state["enabled"]),
        scope="global" if store.package_scope(cwd, pkg) == "global" else "project",
        previous=store.matches(pkg, state.get("previous")),
        files=[name for name, _ in pkg.files],
        requires=dict(pkg.pins),
        dependencies=dict(pkg.dependencies),
        permissions=pkg.permissions,
        granted=sorted(granted(cwd, pkg)),
    )


def _inventory(kernel, name=None, pkg=None):
    cwd = kernel.agent.cwd
    records = store.records(cwd)
    origins = {p.path: meta for p, meta in store.installed()}
    if pkg:
        return _describe(pkg, cwd, records, origins)
    items = [
        dict(name=key, builtin=True, enabled=records.get(key, (None, {}))[1].get("enabled", True))
        for key in kernel.builtins
        if not name or key == name
    ]
    for key, versions in kernel.discover().items():
        if not name or key == name:
            items.extend(_describe(p, cwd, records, origins) for p in versions)
    return {"plugins": items}


def _tools(agent, ref):
    pkg = agent.kernel.resolve(ref)
    if pkg.api != 2 or agent.kernel.sources.get(pkg.name) != pkg:
        raise PermissionError("仅可调用已启用并通过指纹校验的沙箱版本")
    return agent.kernel.plugins[pkg.name].tools


def _call(agent, ref, name, raw):
    from sevolo.plugin_sandbox import MAX_IO

    if raw == "-":
        raw = sys.stdin.buffer.read(MAX_IO + 1)
    try:
        args = json.loads(raw) if len(raw) <= MAX_IO else None
    except (ValueError, RecursionError):
        args = None
    if not isinstance(args, dict):
        raise Usage("工具参数必须是大小受限的 JSON 对象")
    if name not in _tools(agent, ref):
        raise Usage("此插件未注册该工具")
    output = agent.dispatch(dict(id="cli", name=name, args=args))
    if output.startswith("已被拦截:"):
        raise PermissionError(output)
    return dict(ref=ref, tool=name, output=output, usage=agent.usage)


def _run(action, args, machine):
    if action == "help":
        if not machine:
            print(plugin_cli.USAGE)
            print("亦可省略 plugin。使用 --json 获取结构化结果。")
            for key in (*runtime_cli.COMMANDS, "inspect", "config", "tools", "call", "sandbox"):
                print(f"  sevolo {key} {COMMANDS[key]}")
        return dict(commands=COMMANDS, config_fields=FIELDS, schema=1)
    if action in runtime_cli.COMMANDS:
        return runtime_cli.inspect(action, args, machine=machine)
    if action not in COMMANDS or "--session" in args:
        raise Usage("未知命令或参数，请查看 sevolo plugin --help")
    if action == "config":
        return _config(args)
    if action == "sandbox" and not args:
        from sevolo.plugin_sandbox import probe

        return probe()
    count = {"sandbox": 0, "call": 3, "inspect": 1, "tools": 1}.get(action)
    if count is not None and len(args) != count:
        raise Usage(f"用法：sevolo {action} {COMMANDS[action]}")
    from sevolo.agent import Agent

    restore = action in ("tools", "call", "enable", "rollback")
    settings = config.load_config() if action == "call" else dict(config.DEFAULTS)
    if action in ("tools", "call"):
        settings["safe_mode"] = True
    elif restore:
        settings["safe_mode"] = config.load_config().get("safe_mode", False)
    agent = Agent(settings, Path.cwd(), manage_only=True, restore_plugins=restore)
    kernel = agent.kernel
    try:
        if action == "tools":
            return {"tools": [tool.spec for tool in _tools(agent, args[0]).values()]}
        if action == "call":
            return _call(agent, *args)
        if action == "inspect":
            return _inventory(kernel, pkg=kernel.resolve(args[0]))
        if machine and action in ("list", "versions") and len(args) <= 1:
            return _inventory(kernel, *args)
        try:
            result = plugin_cli.operate_locked(kernel, action, args, saved_only=True)
        except Usage:
            raise Usage(f"用法：sevolo {action} {COMMANDS[action]}") from None
        if action in ("install", "update"):
            return _inventory(kernel, pkg=result)
        return result or {"target": args[0] if args else None}
    finally:
        kernel.close()


def main(argv):
    machine = "--json" in argv
    args = [a for a in argv if a != "--json"]
    if args[:1] == ["plugin"]:
        args = args[1:]
    action = args.pop(0) if args else "help"
    if args in (["--help"], ["-h"]):
        action = "help"
    action = {"plugins": "list", "--help": "help", "-h": "help"}.get(action, action)
    response = dict(schema=1, command=action, ok=False)
    status = 0
    try:
        with contextlib.ExitStack() as stack:
            if machine:
                quiet = stack.enter_context(open(os.devnull, "w"))
                stack.enter_context(contextlib.redirect_stdout(quiet))
                stack.enter_context(contextlib.redirect_stderr(quiet))
            if action in COMMANDS and action not in (
                *runtime_cli.COMMANDS,
                "list",
                "versions",
                "tools",
                "call",
                "inspect",
                "sandbox",
                "config",
            ):
                stack.enter_context(plugin_cli.mutation_lock())
            result = _run(action, args, machine)
        response.update(ok=True, result=result)
        if not machine and action in ("config", "inspect", "sandbox", "tools", "call"):
            print(
                result["output"]
                if action == "call"
                else json.dumps(result, ensure_ascii=False, indent=2)
            )
    except (Exception, SystemExit) as exc:
        status = 2 if isinstance(exc, Usage) else 1
        code = "usage" if status == 2 else "permission" if isinstance(exc, PermissionError) else "failed"
        message = (
            str(exc)
            if isinstance(exc, (ValueError, PermissionError))
            else f"操作失败（{type(exc).__name__}）"
        )
        response.update(error=dict(code=code, message=message))
        if not machine:
            print(f"管理操作失败 {message}", file=sys.stderr)
    if machine:
        print(json.dumps(response, ensure_ascii=True))
    return status

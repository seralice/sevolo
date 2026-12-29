"""Offline inspection shared by the ordinary CLI and terminal slash commands."""

from pathlib import Path
import sqlite3

from sevolo import session, ui
from sevolo.plugin_cli import Usage
from sevolo.runtime_store import DB, query

COMMANDS = {
    "tasks": "[--session 会话ID] [--task 任务ID] [--limit 条数]",
    "events": "[--session 会话ID] [--task 任务ID] [--after 序号] [--limit 条数]",
    "stats": "[--session 会话ID] [--task 任务ID]",
}
STATE = {
    "queued": "等待",
    "running": "运行中",
    "succeeded": "完成",
    "failed": "失败",
    "limited": "达到上限",
    "cancelled": "取消",
    "interrupted": "异常中断",
    "denied": "拒绝",
}


def options(action, args):
    values = {}
    for i in range(0, len(args), 2):
        flag = args[i]
        key = flag.removeprefix("--")
        allowed = {"--session", "--task"}
        if action in ("tasks", "events"):
            allowed.add("--limit")
        if action == "events":
            allowed.add("--after")
        if flag not in allowed or key in values or i + 1 >= len(args):
            raise Usage(f"用法：sevolo {action} {COMMANDS[action]}")
        value = args[i + 1]
        if key in ("limit", "after"):
            if not value.isdecimal() or len(value) > 18:
                raise Usage("条数和序号须为非负整数")
            value = int(value)
            if key == "limit" and not 1 <= value <= 500:
                raise Usage("条数须为 1 到 500")
        elif not value:
            raise Usage("ID 不能为空")
        values[key] = value
    return values


def _folder(sid, active):
    if sid:
        folder = session._find_folder(sid)
        if not folder or folder.is_symlink() or not session._safe_id(folder.name):
            raise ValueError("找不到会话或 ID 前缀不唯一")
        return folder
    if active is not None:
        return active.folder
    cwd = str(Path.cwd())
    for meta in session.list_recent(session.MAX_KEEP):
        name = meta.get("id")
        if meta.get("cwd") == cwd and isinstance(name, str) and session._safe_id(name):
            folder = session.SESSIONS_DIR / name
            if (folder / DB).is_file() and not folder.is_symlink():
                return folder
    return None


def inspect(action, args, *, active=None, machine=False):
    params = options(action, args)
    folder = _folder(params.pop("session", None), active)
    try:
        result = query(folder, action, **params)
    except (sqlite3.Error, OSError):
        raise ValueError("无法读取运行记录，请检查文件权限与数据库状态") from None
    if not machine:
        render(action, result)
    return result


def render(action, result):
    if not result["session_id"]:
        ui.plain("当前目录暂无任务记录")
        return
    ui.plain("会话 " + result["session_id"])
    if action == "stats":
        ui.plain(f"任务 {result['tasks']} · 派发 {result['dispatches']} · 汇报 {result['reports']}")
        ui.plain(" · ".join(f"{STATE.get(k, k)} {v}" for k, v in result["statuses"].items()))
        ui.plain(
            f"模型调用 {result['model_calls']} · 失败 {result['model_errors']} · 累计 {result['model_ms']} ms"
        )
        ui.plain(
            f"工具调用 {result['tool_calls']} · 失败 {result['tool_errors']} · 拒绝 {result['denied']} · 累计 {result['tool_ms']} ms"
        )
        ui.plain(
            f"主任务 {result['main_tokens']} Token · 子任务 {result['child_tokens']} Token · 会话保存失败 {result['save_errors']}"
        )
        ui.plain(
            f"Token ↑ {result['input']} ↓ {result['output']} · 缓存读 {result['cache_read']} 写 {result['cache_write']}"
        )
    elif action == "tasks":
        for row in result["tasks"]:
            parent = (" ← " + row["parent_id"][:10]) if row["parent_id"] else ""
            ui.plain(
                f"{row['task_id'][:10]}{parent} · {row['role']} · {STATE[row['status']]} · "
                f"{row['steps']} 轮 · {row['duration_ms']} ms · {row['input'] + row['output']} Token"
            )
    else:
        for row in result["events"]:
            detail = STATE.get(row["status"], "")
            if row["kind"] == "usage":
                detail = f"↑ {row['input']} ↓ {row['output']}"
            ui.plain(
                f"#{row['seq']} {row['task_id'][:10]} · {row['kind']} {row['tool']} {detail} {row['duration_ms']} ms"
            )
        if result["has_more"]:
            ui.plain(f"继续查看请追加 --after {result['next_after']}")


def command(action):
    def run(agent, arg):
        try:
            inspect(action, arg.split(), active=agent.session)
        except (ValueError, OSError) as exc:
            ui.error(str(exc))

    return run
